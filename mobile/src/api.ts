import { z } from "zod";

import * as queries from "./queries";

const baseUrl = (
  process.env.EXPO_PUBLIC_API_URL?.trim() || "https://traein.semyon.ie"
).replace(/\/+$/, "");
const text = z.string().nullable();
const number = z.number().nullable();
const latitude = z.number().min(-90).max(90);
const longitude = z.number().min(-180).max(180);

const train = z.object({
  trainCode: z.string(),
  trainDate: text,
  latitude: latitude.nullable(),
  longitude: longitude.nullable(),
  trainStatus: text,
  direction: text,
  trainType: text,
});

const station = z.object({
  stationCode: z.string(),
  stationDesc: z.string(),
});

const stationEvent = z.object({
  trainCode: z.string(),
  origin: text,
  destination: text,
  trainType: text,
  status: text,
  scheduledArrival: text,
  scheduledDeparture: text,
  expectedArrival: text,
  expectedDeparture: text,
  lateMinutes: number,
});

const busStop = z.object({
  stopId: z.string(),
  stopCode: text,
  stopName: text,
});

const busVehicle = z.object({
  entityId: text,
  vehicleId: text,
  routeId: text,
  routeShortName: text,
  headsign: text,
  operatorName: text,
  latitude,
  longitude,
});

const railFeedStatus = z.object({
  endpoint: z.string(),
  lastSuccessAt: text,
  stale: z.boolean(),
});

const busDeparture = z.object({
  entityId: text,
  tripId: text,
  routeId: text,
  routeShortName: text,
  routeLongName: text,
  operatorName: text,
  headsign: text,
  serviceDate: text,
  scheduledTime: text,
  expectedTime: text,
  delaySeconds: number,
  scheduleRelationship: text,
  fetchedAt: z.string(),
});

const me = z.object({
  id: z.string(),
  email: z.string(),
  display_name: text,
  role: z.string(),
});

const trainsSchema = z.array(train);
const railFeedsSchema = z.array(railFeedStatus).nullable();
const stationsSchema = z.array(station);
const stationBoardSchema = z.array(stationEvent);
const busVehiclesSchema = z.array(busVehicle);
const busRealtimeStatusSchema = z.object({ vehiclesLastSuccessAt: text });
const busStopsSchema = z.array(busStop);
const busBoardSchema = z.array(busDeparture);
const offlinePattern =
  /network request failed|load failed|internet connection appears to be offline/i;

export type Station = z.infer<typeof station>;
export type StationEvent = z.infer<typeof stationEvent>;
export type BusStop = z.infer<typeof busStop>;
export type BusDeparture = z.infer<typeof busDeparture>;
export type RailFeed = z.infer<typeof railFeedStatus>;
export type TokenGetter = () => Promise<string | null>;

export class OfflineError extends Error {
  constructor() {
    super("You appear to be offline. Check your connection and try again.");
    this.name = "OfflineError";
  }
}

export function railFeed(feeds: RailFeed[] | null | undefined, endpoint: string) {
  return feeds?.find((feed) => feed.endpoint === endpoint) ?? null;
}

function decode<T>(schema: z.ZodType<T>, value: unknown) {
  const result = schema.safeParse(value);
  if (!result.success)
    throw new Error("Traein returned an unexpected response.");
  return result.data;
}

function browserOffline() {
  return typeof navigator !== "undefined" && navigator.onLine === false;
}

function offlineCause(error: unknown) {
  if (browserOffline()) return true;
  if (!(error instanceof Error)) return false;
  return offlinePattern.test(error.message);
}

type Limits = {
  anonymous: { until: number };
  signedIn: { until: number };
};

async function request(
  path: "/graphql" | "/auth/me",
  getToken: TokenGetter,
  signal: AbortSignal,
  limits: Limits,
  body?: string,
): Promise<unknown> {
  const headers = new Headers();
  if (body) headers.set("Content-Type", "application/json");
  let token: string | null = null;
  try {
    token = await getToken();
  } catch {
    // public data still works anonymously, only the account needs the token
    if (path === "/auth/me")
      throw new Error("Could not refresh your sign-in. Try again.");
  }
  if (!token && path === "/auth/me") {
    throw new Error("Could not refresh your sign-in. Try again.");
  }
  if (token) headers.set("Authorization", `Bearer ${token}`);

  // the api meters anonymous ips and signed-in users separately, so a 429 on
  // one must not lock out the other
  const limit = token ? limits.signedIn : limits.anonymous;
  if (path === "/graphql" && Date.now() < limit.until) {
    throw new Error("The API request limit has been reached. Try again later.");
  }
  if (browserOffline()) throw new OfflineError();

  const controller = new AbortController();
  const cancel = () => controller.abort();
  signal.addEventListener("abort", cancel, { once: true });
  if (signal.aborted) cancel();
  const timeout = setTimeout(cancel, 15_000);
  try {
    const response = await fetch(baseUrl + path, {
      method: body ? "POST" : "GET",
      headers,
      body,
      signal: controller.signal,
      credentials: "omit",
    });
    if (response.status === 429) {
      if (path === "/graphql") {
        const reset = Number(response.headers.get("X-RateLimit-Reset")) * 1000;
        limit.until = Math.max(
          Date.now() + 300_000,
          Number.isFinite(reset) ? reset : 0,
        );
      }
      throw new Error(
        "The API request limit has been reached. Try again later.",
      );
    }
    if (response.status === 401 && path === "/auth/me") {
      throw new Error(
        "Traein did not accept this sign-in. Try again, or sign out and back in.",
      );
    }
    if (!response.ok)
      throw new Error("Traein could not load this data. Try again.");
    return await response.json();
  } catch (error) {
    if (error instanceof OfflineError) throw error;
    if (controller.signal.aborted && !signal.aborted) {
      throw new Error("Traein took too long to respond. Try again.");
    }
    if (signal.aborted) throw error;
    if (offlineCause(error)) throw new OfflineError();
    if (error instanceof TypeError) {
      throw new Error(
        "Could not reach Traein. Check your connection and try again.",
      );
    }
    if (error instanceof SyntaxError)
      throw new Error("Traein returned an unreadable response.");
    throw error;
  } finally {
    clearTimeout(timeout);
    signal.removeEventListener("abort", cancel);
  }
}

const envelope = z.object({
  data: z.record(z.string(), z.unknown()).nullish(),
  errors: z
    .array(
      z.object({
        path: z.array(z.union([z.string(), z.number()])).optional(),
      }),
    )
    .optional(),
});

export function createApi(getToken: TokenGetter) {
  const limits: Limits = { anonymous: { until: 0 }, signedIn: { until: 0 } };
  async function query(
    document: string,
    variables: Record<string, string | number>,
    signal: AbortSignal,
  ) {
    const response = await request(
      "/graphql",
      getToken,
      signal,
      limits,
      JSON.stringify({
        query: document,
        variables,
      }),
    );
    const parsed = decode(envelope, response);
    return (field: string) => {
      if (
        parsed.errors?.some(({ path }) => path == null || path[0] === field)
      ) {
        throw new Error("Traein could not load this data. Try again.");
      }
      return parsed.data?.[field];
    };
  }

  return {
    async trains(signal: AbortSignal) {
      const field = await query(queries.LIVE_TRAINS, {}, signal);
      return {
        trains: decode(trainsSchema, field("liveTrains")),
        feeds: decode(railFeedsSchema, field("railFeedStatus") ?? null),
      };
    },
    async stations(signal: AbortSignal) {
      const field = await query(queries.STATIONS, {}, signal);
      return decode(stationsSchema, field("stations"));
    },
    async stationBoard(stationCode: string, signal: AbortSignal) {
      const field = await query(
        queries.STATION_BOARD,
        { stationCode, limit: 60 },
        signal,
      );
      return {
        events: decode(stationBoardSchema, field("stationBoard")),
        feeds: decode(railFeedsSchema, field("railFeedStatus") ?? null),
      };
    },
    async busPositions(signal: AbortSignal) {
      // busRealtimeStatus is non-null, so if either field fails the whole
      // response is null and neither is usable on its own
      const field = await query(queries.BUS_VEHICLES, { limit: 2000 }, signal);
      const vehicles = decode(busVehiclesSchema, field("busVehicles"));
      const status = decode(
        busRealtimeStatusSchema,
        field("busRealtimeStatus"),
      );
      return {
        vehicles,
        lastSuccess: status.vehiclesLastSuccessAt,
        receivedAt: Date.now(),
      };
    },
    async busStops(search: string, signal: AbortSignal) {
      const field = await query(
        queries.BUS_STOPS,
        { search, limit: 30 },
        signal,
      );
      return decode(busStopsSchema, field("busStops"));
    },
    async busBoard(stopId: string, signal: AbortSignal) {
      const field = await query(
        queries.BUS_STOP_BOARD,
        { stopId, limit: 30 },
        signal,
      );
      return decode(busBoardSchema, field("busStopBoard"));
    },
    async me(signal: AbortSignal) {
      return decode(me, await request("/auth/me", getToken, signal, limits));
    },
  };
}

export const dublinTime = new Intl.DateTimeFormat("en-IE", {
  timeZone: "Europe/Dublin",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

export function clock(value: string | null) {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? null : dublinTime.format(date);
}

export function feedCaption(feed: RailFeed | null) {
  if (!feed) return null;
  const time = clock(feed.lastSuccessAt);
  if (!time) return feed.stale ? "No successful update" : null;
  return `${feed.stale ? "Last update" : "Updated"} ${time}`;
}

export function updatedLine(message: string, at: number | undefined) {
  if (at == null || !Number.isFinite(at)) return message;
  const time = dublinTime.format(at);
  return time ? `${message} Last updated ${time}.` : message;
}
