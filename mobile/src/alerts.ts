import * as SecureStore from "expo-secure-store";
import { useSyncExternalStore } from "react";
import { z } from "zod";

import { dublinTime, type createApi } from "./api";
import { pushAddress, pushSupported } from "./notifications";
import * as queries from "./queries";
import type { Trip } from "./saved-trips";

type Api = ReturnType<typeof createApi>;
export type AlertRoute = { mode: "rail" | "bus"; from: string; to: string };

const key = "alert-device";
const credentials = z.object({ id: z.string(), token: z.string().min(1) });
const storedDevice = credentials.extend({ address: z.string() });
const time = z.iso.time({ precision: -1 });
const alert = z.object({
  id: z.string(),
  mode: z.enum(["RAIL", "BUS"]),
  from: z.string(),
  to: z.string(),
  days: z.array(z.int().min(1).max(7)).min(1),
  startsAt: time,
  endsAt: time,
  minDelayMinutes: z.int().positive(),
});
const device = z.object({
  id: z.string(),
  quietStartsAt: time,
  quietEndsAt: time,
  alerts: z.array(alert),
});
const config = z.object({ enabled: z.boolean(), androidPush: z.boolean() });

export type TripAlert = z.infer<typeof alert>;
export type AlertSettings = Pick<
  TripAlert,
  "days" | "startsAt" | "endsAt" | "minDelayMinutes"
>;
export type AlertDevice = z.infer<typeof device>;

type State =
  | { kind: "hidden" }
  | { kind: "unavailable" }
  // the server stopped sending, but this phone is still registered
  | { kind: "paused" }
  | { kind: "error"; message: string }
  // forgotten means the server dropped this phone and its alerts
  | { kind: "ready"; device?: AlertDevice; forgotten?: boolean };

let state: State = { kind: pushSupported ? "hidden" : "unavailable" };
let loadedAt = 0;
let loading: Promise<void> | undefined;
const listeners = new Set<() => void>();

function set(next: State) {
  state = next;
  listeners.forEach((listener) => listener());
}

export function useAlerts() {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => state,
    () => state,
  );
}

const unknownDevice = "Alert not found";
const messages: Record<string, string> = {
  "Daily trip alert limit reached":
    "Too many changes today. Try again tomorrow.",
  "Duplicate trip or ten saved alerts already":
    "You can have ten alerts on this phone. Remove one first.",
  "Trip alerts unavailable": "Alerts are unavailable right now. Try again.",
  "Cannot register device": "Traein could not register this phone. Try again.",
  "Invalid trip": "Alerts aren't available for this trip.",
};

export function alertError(error: unknown) {
  const message = error instanceof Error ? error.message : "";
  return messages[message] ?? (message || "Something went wrong. Try again.");
}

async function stored() {
  try {
    const value = await SecureStore.getItemAsync(key);
    return value ? storedDevice.parse(JSON.parse(value)) : undefined;
  } catch {
    return undefined;
  }
}

async function call<T>(
  api: Api,
  document: string,
  schema: z.ZodType<T>,
  variables: Record<string, unknown> = {},
) {
  try {
    return await api.alerts(document, schema, variables);
  } catch (error) {
    if (error instanceof Error && error.message === unknownDevice) {
      await SecureStore.deleteItemAsync(key);
      set({ kind: "ready", forgotten: true });
      throw new Error("Alerts on this phone had expired. Turn them on again.");
    }
    throw error;
  }
}

// google replaces a phone's address now and then, and the old one stops working
async function updateAddress(api: Api, saved: z.infer<typeof storedDevice>) {
  const address = await pushAddress().catch(() => saved.address);
  if (address === saved.address) return;
  await call(api, queries.SET_ALERT_ADDRESS, z.literal(true), {
    token: saved.token,
    endpoint: address,
  });
  await SecureStore.setItemAsync(key, JSON.stringify({ ...saved, address }));
}

async function load(api: Api) {
  if (!pushSupported) return;
  const saved = await stored();
  try {
    const { enabled, androidPush } = await call(
      api,
      queries.ALERT_CONFIG,
      config,
    );
    if (!enabled) set({ kind: saved ? "paused" : "hidden" });
    else if (!androidPush) set({ kind: saved ? "paused" : "unavailable" });
    else if (!saved) set({ kind: "ready" });
    else {
      await updateAddress(api, saved);
      const current = await call(api, queries.ALERT_DEVICE, device, {
        token: saved.token,
      });
      set({ kind: "ready", device: current });
    }
    loadedAt = Date.now();
  } catch (error) {
    if (state.kind === "ready" && state.forgotten) return;
    set(
      saved ? { kind: "error", message: alertError(error) } : { kind: "hidden" },
    );
  }
}

// each read counts towards the 30 changes a day the server allows this phone
const maxAge = 3 * 3_600_000;

export function loadAlerts(api: Api, force = false) {
  if (!force && Date.now() - loadedAt < maxAge) return Promise.resolve();
  loading ??= load(api).finally(() => {
    loading = undefined;
  });
  return loading;
}

async function ready() {
  const saved = await stored();
  if (state.kind !== "ready" || !state.device || !saved)
    throw new Error("Alerts could not be loaded. Try again.");
  return { token: saved.token, device: state.device };
}

async function register(api: Api) {
  const address = await pushAddress();
  const created = await call(api, queries.REGISTER_ALERT_DEVICE, credentials, {
    input: { kind: "ANDROID", endpoint: address },
  });
  await SecureStore.setItemAsync(key, JSON.stringify({ ...created, address }));
  set({
    kind: "ready",
    device: await call(api, queries.ALERT_DEVICE, device, {
      token: created.token,
    }),
  });
}

export function alertRoute(trip: Trip): AlertRoute {
  return trip.mode === "bus"
    ? { mode: "bus", from: trip.from.stopId, to: trip.to.stopId }
    : {
        mode: "rail",
        from: trip.from.stationCode,
        to: trip.to.stationCode,
      };
}

export function findAlert(current: AlertDevice | undefined, route: AlertRoute) {
  return current?.alerts.find(
    (item) =>
      item.mode.toLowerCase() === route.mode &&
      item.from === route.from &&
      item.to === route.to,
  );
}

export async function saveAlert(
  api: Api,
  route: AlertRoute,
  settings: AlertSettings,
) {
  if (!(await stored())) await register(api);
  const { token, device: current } = await ready();
  const existing = findAlert(current, route);
  const saved = await call(api, queries.SAVE_TRIP_ALERT, alert, {
    token,
    id: existing?.id ?? null,
    input: {
      mode: route.mode.toUpperCase(),
      from: route.from,
      to: route.to,
      ...settings,
    },
  });
  set({
    kind: "ready",
    device: {
      ...current,
      alerts: [...current.alerts.filter(({ id }) => id !== saved.id), saved],
    },
  });
}

export async function deleteAlert(api: Api, id: string) {
  const { token, device: current } = await ready();
  await call(api, queries.DELETE_TRIP_ALERT, z.literal(true), { token, id });
  set({
    kind: "ready",
    device: {
      ...current,
      alerts: current.alerts.filter((item) => item.id !== id),
    },
  });
}

export async function deleteTripAlerts(api: Api, trip: Trip) {
  if (!pushSupported || !(await stored())) return;
  if (state.kind !== "ready") await loadAlerts(api, true);
  if (state.kind === "paused") return;
  if (state.kind !== "ready") throw new Error("Alerts could not be loaded.");
  const route = alertRoute(trip);
  const routes =
    route.mode === "bus"
      ? [route]
      : [route, { ...route, from: route.to, to: route.from }];
  const { device: current } = state;
  for (const item of routes) {
    const found = findAlert(current, item);
    if (found) await deleteAlert(api, found.id);
  }
}

export async function setQuietHours(
  api: Api,
  quietStartsAt: string,
  quietEndsAt: string,
) {
  const { token, device: current } = await ready();
  await call(api, queries.SET_ALERT_QUIET_HOURS, z.literal(true), {
    token,
    startsAt: quietStartsAt,
    endsAt: quietEndsAt,
  });
  set({ kind: "ready", device: { ...current, quietStartsAt, quietEndsAt } });
}

export async function turnOffAlerts(api: Api) {
  const saved = await stored();
  if (saved) {
    try {
      await call(api, queries.DELETE_ALERT_DEVICE, z.literal(true), {
        token: saved.token,
      });
    } catch (error) {
      // the server had already forgotten this phone, which is what was asked for
      if (await stored()) throw error;
    }
  }
  await SecureStore.deleteItemAsync(key);
  loadedAt = 0;
  await loadAlerts(api);
}

const minutes = (value: string) =>
  Number(value.slice(0, 2)) * 60 + Number(value.slice(3));
const clock = (value: number) =>
  [Math.floor(value / 60) % 24, value % 60]
    .map((part) => String(part).padStart(2, "0"))
    .join(":");

type Times = Pick<AlertSettings, "startsAt" | "endsAt">;

export function suggestedDays(departure: string, { startsAt, endsAt }: Times) {
  const at = new Date(departure);
  const weekday = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Europe/Dublin",
    weekday: "short",
  }).format(at);
  const day = names.indexOf(weekday) + 1;
  const days = day > 5 ? [day] : [1, 2, 3, 4, 5];
  const overnight = startsAt >= endsAt && dublinTime.format(at) < endsAt;
  return overnight
    ? days.map((d) => (d === 1 ? 7 : d - 1)).sort((a, b) => a - b)
    : days;
}

export function defaultSettings(departure: string | undefined): AlertSettings {
  if (!departure)
    return {
      days: [1, 2, 3, 4, 5],
      startsAt: "07:00",
      endsAt: "09:00",
      minDelayMinutes: 10,
    };
  const left = minutes(dublinTime.format(new Date(departure)));
  const start = Math.floor(left / 30) * 30 + 1440 - 30;
  const times = { startsAt: clock(start), endsAt: clock(start + 120) };
  return {
    days: suggestedDays(departure, times),
    ...times,
    minDelayMinutes: 10,
  };
}

export const names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

export function dayNames(days: number[]) {
  const sorted = [...days].sort((a, b) => a - b);
  const list = sorted.join("");
  if (list === "1234567") return "Every day";
  if (list === "12345") return "Mon to Fri";
  if (list === "67") return "Sat and Sun";
  return sorted.map((day) => names[day - 1]).join(", ");
}

export function insideQuietHours(
  { startsAt, endsAt }: Times,
  quiet: Pick<AlertDevice, "quietStartsAt" | "quietEndsAt">,
) {
  const length = (from: string, to: string) =>
    (minutes(to) - minutes(from) + 1440) % 1440;
  return (
    length(quiet.quietStartsAt, startsAt) + length(startsAt, endsAt) <=
    length(quiet.quietStartsAt, quiet.quietEndsAt)
  );
}
