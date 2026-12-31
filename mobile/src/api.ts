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
  fetchedAt: text,
});

const boardTrain = z.object({
  trainCode: z.string(),
  trainDate: text,
  origin: text,
  destination: text,
  lateMinutes: z.int().nullable(),
});

const station = z.object({
  stationCode: z.string(),
  mainCode: z.string(),
  stationDesc: z.string(),
  stationType: text,
  isDart: z.boolean().nullable(),
  latitude: latitude.nullable(),
  longitude: longitude.nullable(),
});

const stationEvent = z.object({
  trainCode: z.string(),
  trainDate: text,
  origin: text,
  destination: text,
  trainType: text,
  direction: text,
  status: text,
  scheduledArrival: text,
  scheduledDeparture: text,
  expectedArrival: text,
  expectedDeparture: text,
  lateMinutes: number,
  dueIn: number,
  lastLocation: text,
});

const instant = z.iso.datetime({ offset: true });
const tripStation = z.object({ code: z.string(), name: z.string() });
const usualRun = z
  .object({
    runs: z.int().min(5).max(20),
    since: z.iso.date(),
    dayKind: z.enum(["WEEKDAY", "SATURDAY", "SUNDAY"]),
    within5: z.int().nonnegative(),
    late6to10: z.int().nonnegative(),
    over10: z.int().nonnegative(),
    medianDelayMinutes: z.int(),
  })
  .refine((run) => run.within5 + run.late6to10 + run.over10 === run.runs);

const arrivalRange = z
  .object({
    earliest: instant,
    likely: instant,
    latest: instant,
    runs: z.int().positive(),
  })
  .refine(({ earliest, latest }) => Date.parse(earliest) <= Date.parse(latest));

const arriveByResult = z
  .object({
    inTime: z.int().nonnegative(),
    runs: z.int().positive(),
    basis: z.enum(["USUAL", "LIVE"]),
    chance: z.enum(["VERY_LIKELY", "PROBABLE", "EITHER_WAY", "UNLIKELY"]),
  })
  .refine(({ inTime, runs }) => inTime <= runs);

const tripTrouble = z.object({
  fromName: z.string().trim().min(1),
  toName: z.string().trim().min(1),
  trains: z.int().min(2),
  lostMinutes: z.int().positive(),
  until: instant,
});

const tripTrain = z.object({
  trainCode: z.string(),
  trainDate: z.iso.date(),
  origin: text,
  destination: text,
  state: z
    .string()
    .pipe(
      z
        .enum(["SCHEDULED", "LIVE", "DEPARTED", "ARRIVED", "CANCELLED"])
        .catch("SCHEDULED"),
    ),
  tracked: z.boolean(),
  scheduledDeparture: instant,
  expectedDeparture: instant.nullable(),
  departureDelayMinutes: z.int().nullable(),
  scheduledArrival: instant,
  expectedArrival: instant.nullable(),
  arrivalDelayMinutes: z.int().nullable(),
  lastLocation: text,
  lastSeenAt: instant.nullable(),
  arrivalRange: arrivalRange.nullable(),
  arriveBy: arriveByResult.nullable(),
  trouble: tripTrouble.nullish().catch(null),
  usual: usualRun.nullable(),
});

const railTrip = z.object({
  from: tripStation,
  to: tripStation,
  trains: z.array(tripTrain),
  hasTimetable: z.boolean(),
  timetableUpdatedAt: instant.nullable(),
  liveUpdatedAt: instant.nullable(),
  liveStale: z.boolean(),
});

export type TripTrain = z.infer<typeof tripTrain>;

const journeyStop = z.object({
  locationCode: text,
  locationFullName: text,
  locationOrder: z.number(),
  trainOrigin: text,
  trainDestination: text,
  scheduledArrival: text,
  scheduledDeparture: text,
  expectedArrival: text,
  expectedDeparture: text,
  actualArrival: text,
  actualDeparture: text,
  stopType: text,
});

const busStop = z.object({
  stopId: z.string(),
  stopCode: text,
  stopName: text,
  latitude: latitude.nullable(),
  longitude: longitude.nullable(),
});

const busTimeSource = z
  .string()
  .pipe(
    z.enum(["REPORTED", "CARRIED_FORWARD", "POSITION", "NONE"]).catch("NONE"),
  );
const busState = z
  .string()
  .pipe(z.enum(["LIVE", "CANCELLED", "SCHEDULED", "UNKNOWN"]).catch("UNKNOWN"));
const tripBus = z.object({
  tripId: z.string(),
  serviceDate: z.iso.date(),
  routeShortName: text,
  headsign: text,
  origin: text,
  destination: text,
  operatorName: text.optional(),
  operatorHasLive: z.boolean().optional(),
  state: busState,
  scheduledDeparture: instant,
  expectedDeparture: instant.nullable(),
  departureDelayMinutes: z.int().nullable(),
  departureSource: busTimeSource,
  scheduledArrival: instant,
  expectedArrival: instant.nullable(),
  arrivalDelayMinutes: z.int().nullable(),
  arrivalSource: busTimeSource,
  lastSeenAt: instant.nullable(),
  tracked: z.boolean(),
});

const tripStop = z.object({ stopId: z.string(), name: z.string() });
const busTrip = z.object({
  from: tripStop,
  to: tripStop,
  buses: z.array(tripBus),
  hasTimetable: z.boolean(),
  timetableUpdatedAt: instant.nullable(),
  liveUpdatedAt: instant.nullable(),
  liveStale: z.boolean(),
});

export type TripBus = z.infer<typeof tripBus>;

const busTripStop = z.object({
  sequence: z.int(),
  stopId: z.string(),
  name: z.string(),
  scheduled: instant,
  expected: instant.nullable(),
  delayMinutes: z.int().nullable(),
  source: busTimeSource,
  skipped: z.boolean(),
  changeMinutes: z.int().nullable(),
});

const busTripStops = tripBus
  .pick({
    tripId: true,
    serviceDate: true,
    routeShortName: true,
    headsign: true,
    state: true,
    lastSeenAt: true,
  })
  .extend({
    operatorName: text,
    operatorHasLive: z.boolean(),
    liveStale: z.boolean(),
    stops: z.array(busTripStop),
  });

export type BusTripStops = z.infer<typeof busTripStops>;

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

const railFeeds = z
  .array(
    z.object({
      endpoint: z.string(),
      lastSuccessAt: text,
      stale: z.boolean(),
    }),
  )
  .nullable();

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

export type Station = z.infer<typeof station>;
export type LiveTrain = Awaited<
  ReturnType<ReturnType<typeof createApi>["trains"]>
>["trains"][number];
export type JourneyStop = z.infer<typeof journeyStop>;
export type BusStop = z.infer<typeof busStop>;
export type TokenGetter = () => Promise<string | null>;

function decode<T>(schema: z.ZodType<T>, value: unknown) {
  const result = schema.safeParse(value);
  if (!result.success)
    throw new Error("Traein returned an unexpected response.");
  return result.data;
}

function feedIsStale(value: unknown, endpoint: string) {
  const feeds = decode(railFeeds, value ?? null);
  return feeds?.find((feed) => feed.endpoint === endpoint)?.stale ?? false;
}

function unreachable(): never {
  throw new Error(
    "Could not reach Traein. Check your connection and try again.",
  );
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
    }).catch(unreachable);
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
    return JSON.parse(await response.text().catch(unreachable));
  } catch (error) {
    if (controller.signal.aborted && !signal.aborted) {
      throw new Error("Traein took too long to respond. Try again.");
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
        message: z.string().optional(),
        path: z.array(z.union([z.string(), z.number()])).optional(),
      }),
    )
    .optional(),
});

export function createApi(getToken: TokenGetter) {
  const limits: Limits = { anonymous: { until: 0 }, signedIn: { until: 0 } };
  let legacyRailTrip = false;
  let legacyBusTrip = false;
  let stopsUnsupported = false;
  async function query(
    document: string,
    variables: Record<string, string | number | null>,
    signal: AbortSignal,
  ): Promise<(field: string) => unknown> {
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
    const missing = (name: string) =>
      parsed.errors?.some(
        ({ message }) =>
          /(?:unknown field|cannot query field) ["'](\w+)["']/i.exec(
            message ?? "",
          )?.[1] === name,
      );
    if (document === queries.RAIL_TRIP && missing("trouble")) {
      legacyRailTrip = true;
      return query(queries.LEGACY_RAIL_TRIP, variables, signal);
    }
    if (document === queries.BUS_TRIP_STOPS && missing("busTripStops")) {
      stopsUnsupported = true;
    }
    if (
      document === queries.BUS_TRIP &&
      (missing("operatorName") || missing("operatorHasLive"))
    ) {
      legacyBusTrip = true;
      return query(queries.LEGACY_BUS_TRIP, variables, signal);
    }
    return (field: string) => {
      if (
        parsed.errors?.some(({ path }) => {
          if (path == null) return true;
          if (path[0] !== field) return false;
          return !(
            field === "railTrip" &&
            path[1] === "trains" &&
            path[3] === "trouble"
          );
        })
      ) {
        throw new Error("Traein could not load this data. Try again.");
      }
      return parsed.data?.[field];
    };
  }

  return {
    async trains(signal: AbortSignal) {
      const field = await query(queries.LIVE_TRAINS, {}, signal);
      const board = decode(z.array(boardTrain), field("countryBoard"));
      return {
        // a board's delay is for one stop, so a train only borrows its ends
        trains: decode(z.array(train), field("liveTrains")).map((item) => {
          const named = board.find(
            ({ trainCode, trainDate }) =>
              trainCode === item.trainCode && trainDate === item.trainDate,
          );
          return {
            ...item,
            origin: named?.origin ?? null,
            destination: named?.destination ?? null,
          };
        }),
        delays: board.map(({ lateMinutes }) => lateMinutes ?? 0),
        stale: feedIsStale(field("railFeedStatus"), "getCurrentTrainsXML"),
      };
    },
    async stations(signal: AbortSignal) {
      const field = await query(queries.STATIONS, {}, signal);
      return decode(z.array(station), field("stations")).filter(
        ({ stationCode, mainCode }) => stationCode === mainCode,
      );
    },
    async stationBoard(stationCode: string, signal: AbortSignal) {
      const field = await query(
        queries.STATION_BOARD,
        { stationCode, limit: 60 },
        signal,
      );
      return {
        events: decode(z.array(stationEvent), field("stationBoard")),
        stale: feedIsStale(field("railFeedStatus"), "getStationDataByCodeXML"),
      };
    },
    async railTrip(
      from: string,
      to: string,
      arriveBy: string | null,
      signal: AbortSignal,
    ) {
      const field = await query(
        legacyRailTrip ? queries.LEGACY_RAIL_TRIP : queries.RAIL_TRIP,
        { from, to, arriveBy },
        signal,
      );
      return decode(railTrip, field("railTrip"));
    },
    async trainJourney(
      trainCode: string,
      trainDate: string | null,
      signal: AbortSignal,
    ) {
      const field = await query(
        queries.TRAIN_JOURNEY,
        { trainCode, trainDate },
        signal,
      );
      return {
        stops: decode(z.array(journeyStop), field("trainJourney")),
        stale: feedIsStale(field("railFeedStatus"), "getTrainMovementsXML"),
      };
    },
    async busPositions(signal: AbortSignal) {
      // busRealtimeStatus is non-null, so if either field fails the whole
      // response is null and neither is usable on its own
      const field = await query(queries.BUS_VEHICLES, { limit: 2000 }, signal);
      const vehicles = decode(z.array(busVehicle), field("busVehicles"));
      const status = decode(
        z.object({ vehiclesLastSuccessAt: text }),
        field("busRealtimeStatus"),
      );
      return {
        vehicles,
        lastSuccess: status.vehiclesLastSuccessAt,
        receivedAt: Date.now(),
      };
    },
    async busTrip(fromStopId: string, toStopId: string, signal: AbortSignal) {
      const field = await query(
        legacyBusTrip ? queries.LEGACY_BUS_TRIP : queries.BUS_TRIP,
        { fromStopId, toStopId },
        signal,
      );
      return decode(busTrip, field("busTrip"));
    },
    async busTripStops(
      tripId: string,
      serviceDate: string,
      to: string,
      signal: AbortSignal,
    ) {
      if (stopsUnsupported) return undefined;
      const field = await query(
        queries.BUS_TRIP_STOPS,
        { tripId, serviceDate, to },
        signal,
      );
      if (stopsUnsupported) return undefined;
      return decode(busTripStops.nullable(), field("busTripStops"));
    },
    async busStops(search: string, signal: AbortSignal) {
      const field = await query(
        queries.BUS_STOPS,
        { search, limit: 30 },
        signal,
      );
      return decode(z.array(busStop), field("busStops"));
    },
    async busBoard(stopId: string, signal: AbortSignal) {
      const field = await query(
        queries.BUS_STOP_BOARD,
        { stopId, limit: 30 },
        signal,
      );
      return decode(z.array(busDeparture), field("busStopBoard"));
    },
    async alerts<T>(
      document: string,
      schema: z.ZodType<T>,
      variables: Record<string, unknown>,
    ) {
      const parsed = decode(
        envelope,
        await request(
          "/graphql",
          getToken,
          new AbortController().signal,
          limits,
          JSON.stringify({ query: document, variables }),
        ),
      );
      if (parsed.errors?.length) throw new Error(parsed.errors[0].message);
      return decode(schema, parsed.data?.result);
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
