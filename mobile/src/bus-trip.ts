import type { TripBus } from "./api";
import { delayStatus, type DelayStatus } from "./delay";
import { dayLabel, tripTime } from "./trip";

export const positionLabel = "Worked out from its position";

function scheduledOnly(bus: TripBus, now: number) {
  return (
    bus.state !== "LIVE" ||
    Date.parse(bus.scheduledDeparture) - now > 45 * 60_000
  );
}

function hasDeparture(bus: TripBus) {
  return (
    bus.departureSource !== "NONE" &&
    bus.expectedDeparture !== null &&
    bus.departureDelayMinutes !== null &&
    (bus.tracked ||
      bus.departureSource === "POSITION" ||
      bus.departureDelayMinutes !== 0)
  );
}

export function busDeparture(bus: TripBus, now: number) {
  if (scheduledOnly(bus, now) || !hasDeparture(bus))
    return bus.scheduledDeparture;
  return bus.expectedDeparture ?? bus.scheduledDeparture;
}

export function busStatus(
  bus: TripBus,
  now: number,
  stale: boolean,
): DelayStatus {
  if (bus.state === "CANCELLED") return { label: "Cancelled", tone: "bad" };
  if (bus.state === "SCHEDULED")
    return { label: "Timetable only", tone: "secondary" };
  if (bus.state === "UNKNOWN")
    return { label: "Live status unavailable", tone: "secondary" };
  if (scheduledOnly(bus, now)) return { label: "Scheduled", tone: "secondary" };
  const delay = bus.departureDelayMinutes;
  if (!hasDeparture(bus) || delay === null)
    return { label: "No delay reported", tone: "secondary" };
  if (stale && delay === 0)
    return { label: "Live time out of date", tone: "warn" };
  const { label, tone: current } = delayStatus(delay);
  const tone = stale ? "warn" : current;
  if (bus.departureSource === "POSITION")
    return {
      label: `${stale ? "Last estimate" : "Estimated"} ${label === "On time" ? "on time" : label}`,
      tone,
    };
  const source =
    bus.departureSource === "CARRIED_FORWARD" ? " from an earlier stop" : "";
  return { label: (stale ? "Last report: " : "") + label + source, tone };
}

export function operatorInfo(
  bus: Pick<TripBus, "operatorName" | "operatorHasLive" | "state">,
) {
  if (bus.state === "SCHEDULED" && bus.operatorHasLive === false)
    return `${bus.operatorName || "This operator"} doesn't share live times`;
  return bus.operatorName;
}

export function busExpectedArrival(bus: TripBus, now: number) {
  if (
    scheduledOnly(bus, now) ||
    bus.arrivalSource === "NONE" ||
    (!bus.tracked &&
      bus.arrivalSource !== "POSITION" &&
      bus.arrivalDelayMinutes === 0)
  )
    return null;
  return bus.expectedArrival;
}

export function busArrival(bus: TripBus, now: number, stale: boolean) {
  if (bus.state === "CANCELLED") return null;
  const day = dayLabel(busDeparture(bus, now), now);
  const expected = busExpectedArrival(bus, now);
  if (!expected)
    return `Scheduled arrival ${tripTime(bus.scheduledArrival, now, day)}`;
  const sameSource =
    bus.departureSource === "CARRIED_FORWARD" && hasDeparture(bus);
  const source =
    bus.arrivalSource === "CARRIED_FORWARD" && !sameSource
      ? " from an earlier stop"
      : "";
  const label = stale ? "Last arrival estimate" : "Expected arrival";
  return `${label} ${tripTime(expected, now, day)}${source}`;
}

export function positionNote(bus: TripBus, now: number) {
  if (bus.state === "CANCELLED" || scheduledOnly(bus, now)) return null;
  const departure = bus.departureSource === "POSITION" && hasDeparture(bus);
  const arrival = bus.arrivalSource === "POSITION" && !!bus.expectedArrival;
  if (departure && arrival) return positionLabel;
  if (departure) return `Departure ${positionLabel.toLowerCase()}`;
  return arrival ? `Arrival ${positionLabel.toLowerCase()}` : null;
}

export function orderBuses(buses: TripBus[], now: number) {
  const time = (bus: TripBus) => Date.parse(busDeparture(bus, now));
  const upcoming = buses
    .filter((bus) => bus.state === "CANCELLED" || time(bus) + 60_000 > now)
    .sort((a, b) => time(a) - time(b));
  const next = upcoming.find((bus) => bus.state !== "CANCELLED");
  const split = next ? upcoming.indexOf(next) + 1 : upcoming.length;
  return {
    next,
    headline: upcoming.slice(0, split),
    later: upcoming.slice(split),
  };
}
