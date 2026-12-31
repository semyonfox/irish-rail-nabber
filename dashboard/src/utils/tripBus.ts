import type { BusConnection, TripBus } from "../graphql/trip";
import { delayLabel, delayTone } from "./format";

export const positionLabel = "Worked out from its position";

export function scheduledOnly(bus: TripBus, now: number) {
  return bus.state !== "LIVE" || Date.parse(bus.scheduledDeparture) - now > 45 * 60_000;
}

export function busEstimate(bus: TripBus, point: "arrival" | "departure", now: number) {
  const source = bus[`${point}Source`];
  const delay = bus[`${point}DelayMinutes`];
  if (
    scheduledOnly(bus, now) ||
    (source !== "REPORTED" && source !== "CARRIED_FORWARD" && source !== "POSITION") ||
    delay === null ||
    (delay === 0 && !bus.tracked && source !== "POSITION")
  )
    return null;
  return point === "arrival" ? bus.expectedArrival : bus.expectedDeparture;
}

export function busStatus(bus: TripBus, now: number, stale: boolean) {
  if (bus.state === "CANCELLED") return { label: "Cancelled", tone: "bad" };
  if (bus.state === "SCHEDULED") return { label: "Timetable only", tone: "neutral" };
  if (scheduledOnly(bus, now)) return null;
  const delay = bus.departureDelayMinutes;
  if (delay === null || !busEstimate(bus, "departure", now)) {
    return { label: "No delay reported", tone: "neutral" };
  }
  if (stale && delay === 0) return { label: "Live time out of date", tone: "warn" };
  if (bus.departureSource === "POSITION") {
    return {
      label: `${stale ? "Last estimate" : "Estimated"} ${delayLabel(delay).toLowerCase()}`,
      tone: stale ? "warn" : delayTone(delay),
    };
  }
  const source = bus.departureSource === "CARRIED_FORWARD" ? " from an earlier stop" : "";
  return {
    label: `${stale ? "Last reported " : ""}${delayLabel(delay)}${source}`,
    tone: stale ? "warn" : delayTone(delay),
  };
}

export function changeStatus(change: BusConnection, now: number, stale: boolean) {
  const { first, second } = change;
  const expired =
    stale ||
    [first, second].some((bus) => {
      if (!bus.lastSeenAt) return false;
      const age = now - Date.parse(bus.lastSeenAt);
      return age < 0 || age >= 4 * 60_000;
    });
  const arrival = !expired && busEstimate(first, "arrival", now);
  const departure = !expired && busEstimate(second, "departure", now);
  const source =
    arrival && departure
      ? "Live estimates"
      : arrival
        ? "Live arrival, scheduled departure"
        : departure
          ? "Scheduled arrival, live departure"
          : "Timetable";
  const states = {
    FINE: { label: "Fine", tone: "ok" },
    TIGHT: { label: "Tight", tone: "warn" },
    MISSED: { label: "May miss it", tone: "bad" },
    NOT_KNOWN: { label: "Not known", tone: "neutral" },
  };
  const state = expired ? change.timetableState : change.state;
  const spare = expired
    ? (Date.parse(second.scheduledDeparture) - Date.parse(first.scheduledArrival)) / 1000 -
      change.changeSeconds
    : change.spareSeconds;
  const minutes = Math.floor(spare / 60);
  return {
    ...states[state],
    state,
    expired,
    source,
    reason:
      (state === "FINE" || state === "TIGHT") && minutes >= 0
        ? `${minutes ? `About ${minutes}` : "Under 1"} min to spare.`
        : change.reason,
  };
}
