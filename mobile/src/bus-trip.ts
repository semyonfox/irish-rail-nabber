import type { TripBus } from "./api";
import { delayStatus, type DelayStatus } from "./delay";
import { dayLabel, tripTime } from "./trip";

function scheduledOnly(bus: TripBus, now: number) {
  return Date.parse(bus.scheduledDeparture) - now > 45 * 60_000;
}

function hasDeparture(bus: TripBus) {
  return (
    bus.departureSource !== "NONE" &&
    bus.expectedDeparture !== null &&
    bus.departureDelayMinutes !== null &&
    (bus.tracked || bus.departureDelayMinutes !== 0)
  );
}

export function busDeparture(bus: TripBus, now: number) {
  if (
    bus.state === "CANCELLED" ||
    scheduledOnly(bus, now) ||
    !hasDeparture(bus)
  )
    return bus.scheduledDeparture;
  return bus.expectedDeparture ?? bus.scheduledDeparture;
}

export function busStatus(
  bus: TripBus,
  now: number,
  stale: boolean,
): DelayStatus {
  if (bus.state === "CANCELLED") return { label: "Cancelled", tone: "bad" };
  if (scheduledOnly(bus, now)) return { label: "Scheduled", tone: "secondary" };
  const delay = bus.departureDelayMinutes;
  if (!hasDeparture(bus) || delay === null)
    return { label: "No delay reported", tone: "secondary" };
  if (stale && delay === 0)
    return { label: "Live time out of date", tone: "secondary" };
  const { label, tone } = delayStatus(delay);
  const source =
    bus.departureSource === "CARRIED_FORWARD" ? " from an earlier stop" : "";
  return { label: (stale ? "Last report: " : "") + label + source, tone };
}

export function busArrival(bus: TripBus, now: number, stale: boolean) {
  if (bus.state === "CANCELLED") return null;
  const day = dayLabel(busDeparture(bus, now), now);
  if (
    scheduledOnly(bus, now) ||
    !bus.expectedArrival ||
    bus.arrivalSource === "NONE" ||
    (!bus.tracked && bus.arrivalDelayMinutes === 0)
  )
    return `Scheduled arrival ${tripTime(bus.scheduledArrival, now, day)}`;
  const sameSource =
    bus.departureSource === "CARRIED_FORWARD" && hasDeparture(bus);
  const source =
    bus.arrivalSource === "CARRIED_FORWARD" && !sameSource
      ? " from an earlier stop"
      : "";
  const label = stale ? "Last arrival estimate" : "Expected arrival";
  return `${label} ${tripTime(bus.expectedArrival, now, day)}${source}`;
}

export function orderBuses(buses: TripBus[], now: number) {
  const time = (bus: TripBus) => Date.parse(busDeparture(bus, now));
  const upcoming = buses
    .filter((bus) => bus.state === "CANCELLED" || time(bus) >= now)
    .sort((a, b) => time(a) - time(b));
  const next = upcoming.find((bus) => bus.state !== "CANCELLED");
  const split = next ? upcoming.indexOf(next) + 1 : upcoming.length;
  return {
    next,
    headline: upcoming.slice(0, split),
    later: upcoming.slice(split),
  };
}
