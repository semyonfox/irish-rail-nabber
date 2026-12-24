import type { TripBus } from "../graphql/trip";
import { delayLabel, delayTone } from "./format";

export function scheduledOnly(bus: TripBus, now: number) {
  return bus.state !== "LIVE" || Date.parse(bus.scheduledDeparture) - now > 45 * 60_000;
}

export function busEstimate(bus: TripBus, point: "arrival" | "departure", now: number) {
  const source = bus[`${point}Source`];
  const delay = bus[`${point}DelayMinutes`];
  if (
    scheduledOnly(bus, now) ||
    (source !== "REPORTED" && source !== "CARRIED_FORWARD") ||
    delay === null ||
    (delay === 0 && !bus.tracked)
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
  const source = bus.departureSource === "CARRIED_FORWARD" ? " from an earlier stop" : "";
  return {
    label: `${stale ? "Last reported " : ""}${delayLabel(delay)}${source}`,
    tone: stale ? "warn" : delayTone(delay),
  };
}
