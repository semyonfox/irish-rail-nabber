import { useSyncExternalStore } from "react";
import type { AnyVariables, Client, TypedDocumentNode } from "urql";
import {
  ALERT_CONFIG,
  ALERT_DEVICE,
  DELETE_ALERT_DEVICE,
  DELETE_TRIP_ALERT,
  REGISTER_ALERT_DEVICE,
  SAVE_TRIP_ALERT,
  SET_ALERT_QUIET_HOURS,
  type AlertDevice,
} from "../graphql/alerts";
import type { AlertSettings } from "./alertSettings";

export interface AlertRoute {
  mode: "RAIL" | "BUS";
  from: string;
  to: string;
}

type State =
  | { kind: "hidden" }
  // the server stopped sending, but this browser is still registered
  | { kind: "paused" }
  | { kind: "error"; message: string }
  // forgotten means the server or the browser dropped the subscription
  | { kind: "ready"; publicKey: string; device?: AlertDevice; forgotten?: boolean };

const storageKey = "traein-alerts";
let state: State = { kind: "hidden" };
let loadedAt = 0;
let loading: Promise<void> | undefined;
const listeners = new Set<() => void>();

function set(next: State) {
  state = next;
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useAlerts() {
  return useSyncExternalStore(subscribe, () => state);
}

function storedToken() {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(storageKey) ?? "null");
    return typeof saved === "object" &&
      saved !== null &&
      "token" in saved &&
      typeof saved.token === "string"
      ? saved.token
      : undefined;
  } catch {
    return undefined;
  }
}

const unknownDevice = "Alert not found";
const messages: Record<string, string> = {
  "Daily trip alert limit reached": "Too many changes today. Try again tomorrow.",
  "Duplicate trip or ten saved alerts already":
    "You can have ten alerts in this browser. Remove one first.",
  "Trip alerts unavailable": "Alerts are unavailable right now. Try again.",
  "Cannot register device": "Traein couldn’t register this browser. Try again.",
  "Invalid trip": "Alerts aren’t available for this trip.",
};

export function alertError(error: unknown) {
  const message = error instanceof Error ? error.message : "";
  return messages[message] ?? (message || "Something went wrong. Try again.");
}

function result<T>(response: {
  data?: { result: T };
  error?: { graphQLErrors: { message: string }[] };
}) {
  if (response.error || !response.data)
    throw new Error(
      response.error?.graphQLErrors[0]?.message ??
        "Couldn’t reach Traein. Check your connection and try again.",
    );
  return response.data.result;
}

export const expiredMessage = "Alerts in this browser had expired. Turn them on again.";

async function mutate<T, V extends AnyVariables>(
  client: Client,
  document: TypedDocumentNode<{ result: T }, V>,
  variables: V,
) {
  try {
    return result(await client.mutation(document, variables).toPromise());
  } catch (error) {
    if (error instanceof Error && error.message === unknownDevice) {
      localStorage.removeItem(storageKey);
      if (state.kind === "ready")
        set({ kind: "ready", publicKey: state.publicKey, forgotten: true });
      throw new Error(expiredMessage, { cause: error });
    }
    throw error;
  }
}

async function subscription() {
  const registration = await navigator.serviceWorker.getRegistration("/sw.js");
  return registration?.pushManager.getSubscription();
}

async function load(client: Client) {
  if (!("serviceWorker" in navigator && "PushManager" in window && "Notification" in window))
    return;
  const token = storedToken();
  try {
    const { enabled, webPushPublicKey: publicKey } = result(
      await client.query(ALERT_CONFIG, {}, { requestPolicy: "network-only" }).toPromise(),
    );
    if (!enabled || !publicKey) set({ kind: token ? "paused" : "hidden" });
    else if (!token) set({ kind: "ready", publicKey });
    else if (await subscription()) {
      if (state.kind !== "ready") set({ kind: "ready", publicKey });
      set({ kind: "ready", publicKey, device: await mutate(client, ALERT_DEVICE, { token }) });
    } else {
      // clearing notification permission also drops the address the server holds
      await mutate(client, DELETE_ALERT_DEVICE, { token });
      localStorage.removeItem(storageKey);
      set({ kind: "ready", publicKey, forgotten: true });
    }
    loadedAt = Date.now();
  } catch (error) {
    if (state.kind === "ready" && state.forgotten) return;
    set(token ? { kind: "error", message: alertError(error) } : { kind: "hidden" });
  }
}

// each read counts towards the 30 changes a day the server allows this browser
const maxAge = 3 * 3_600_000;

export function loadAlerts(client: Client, force = false) {
  if (!force && Date.now() - loadedAt < maxAge) return Promise.resolve();
  loading ??= load(client).finally(() => {
    loading = undefined;
  });
  return loading;
}

function ready() {
  const token = storedToken();
  if (state.kind !== "ready" || !state.device || !token)
    throw new Error("Alerts couldn’t be loaded. Try again.");
  return { token, device: state.device, publicKey: state.publicKey };
}

async function pushAddress(applicationServerKey: string) {
  await navigator.serviceWorker.register("/sw.js");
  const { pushManager } = await navigator.serviceWorker.ready;
  // one made for an older server key can't be reused
  await (await pushManager.getSubscription())?.unsubscribe();
  return pushManager.subscribe({ userVisibleOnly: true, applicationServerKey });
}

async function register(client: Client) {
  if (state.kind !== "ready") throw new Error("Alerts couldn’t be loaded. Try again.");
  const { publicKey } = state;
  const { endpoint, keys } = (await pushAddress(publicKey)).toJSON();
  const created = await mutate(client, REGISTER_ALERT_DEVICE, {
    input: { kind: "WEB", endpoint, keys: { p256dh: keys?.p256dh, auth: keys?.auth } },
  });
  localStorage.setItem(storageKey, JSON.stringify(created));
  const device = await mutate(client, ALERT_DEVICE, { token: created.token });
  set({ kind: "ready", publicKey, device });
}

export function findAlert(device: AlertDevice | undefined, { mode, from, to }: AlertRoute) {
  return device?.alerts.find((item) => item.mode === mode && item.from === from && item.to === to);
}

export async function saveAlert(client: Client, route: AlertRoute, settings: AlertSettings) {
  if (!storedToken()) await register(client);
  const { token, device, publicKey } = ready();
  const { mode, from, to } = route;
  const { days, startsAt, endsAt, minDelayMinutes } = settings;
  const saved = await mutate(client, SAVE_TRIP_ALERT, {
    token,
    id: findAlert(device, route)?.id,
    input: { mode, from, to, days, startsAt, endsAt, minDelayMinutes },
  });
  const alerts = [...device.alerts.filter(({ id }) => id !== saved.id), saved];
  set({ kind: "ready", publicKey, device: { ...device, alerts } });
}

export async function deleteAlert(client: Client, id: string) {
  const { token, device, publicKey } = ready();
  await mutate(client, DELETE_TRIP_ALERT, { token, id });
  const alerts = device.alerts.filter((item) => item.id !== id);
  set({ kind: "ready", publicKey, device: { ...device, alerts } });
}

export async function deleteTripAlerts(client: Client, route: AlertRoute) {
  if (!storedToken()) return;
  if (state.kind !== "ready") await loadAlerts(client, true);
  if (state.kind === "paused" || state.kind === "hidden") return;
  if (state.kind === "error") throw new Error(state.message);
  const routes =
    route.mode === "BUS" ? [route] : [route, { ...route, from: route.to, to: route.from }];
  const { device } = state;
  for (const item of routes) {
    const found = findAlert(device, item);
    if (found) await deleteAlert(client, found.id);
  }
}

export async function setQuietHours(client: Client, quietStartsAt: string, quietEndsAt: string) {
  const { token, device, publicKey } = ready();
  await mutate(client, SET_ALERT_QUIET_HOURS, {
    token,
    startsAt: quietStartsAt,
    endsAt: quietEndsAt,
  });
  set({ kind: "ready", publicKey, device: { ...device, quietStartsAt, quietEndsAt } });
}

export async function turnOffAlerts(client: Client) {
  const token = storedToken();
  if (token) {
    try {
      await mutate(client, DELETE_ALERT_DEVICE, { token });
    } catch (error) {
      // the server had already forgotten this browser, which is what was asked for
      if (storedToken()) throw error;
    }
  }
  localStorage.removeItem(storageKey);
  await (await subscription())?.unsubscribe();
  loadedAt = 0;
  await loadAlerts(client);
}
