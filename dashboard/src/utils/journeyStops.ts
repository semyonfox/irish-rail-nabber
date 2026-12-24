import type { BusTripStops } from "../graphql/trip";
import { formatTime } from "./format";
import { tripTime } from "./trip";
import { positionLabel } from "./tripBus";

export interface Movement {
  locationCode: string | null;
  locationFullName: string | null;
  locationOrder: number;
  locationType: string | null;
  trainOrigin: string | null;
  trainDestination: string | null;
  scheduledArrival: string | null;
  scheduledDeparture: string | null;
  expectedArrival: string | null;
  expectedDeparture: string | null;
  actualArrival: string | null;
  actualDeparture: string | null;
  stopType: string | null;
}

export interface JourneyStop {
  sequence: number;
  code: string | null;
  name: string;
  scheduled: string | null;
  time: string | null;
  label: "Left" | "Arrived" | "Expected";
  delay: number | null;
  change: string | null;
  note: string | null;
  skipped?: boolean;
}

function change(minutes: number | null, previous: string | undefined) {
  if (!previous || minutes === null || Math.abs(minutes) < 1) return null;
  return `${minutes > 0 ? "+" : "−"}${Math.abs(minutes)} since ${previous}`;
}

function seconds(time: string) {
  const [hours, mins, secs = 0] = time.split(":").map(Number);
  return (hours * 60 + mins) * 60 + secs;
}

function railDelaySeconds(scheduled: string | null, observed: string | null) {
  if (!scheduled || !observed) return null;
  const diff = seconds(observed) - seconds(scheduled);
  if (!Number.isFinite(diff)) return null;
  if (diff < -43_200) return diff + 86_400;
  if (diff > 43_200) return diff - 86_400;
  return diff;
}

function isDeparture(stop: Movement, from?: string) {
  if (stop.locationType === "O") return true;
  if (stop.locationType === "D") return false;
  if (stop.actualDeparture) return true;
  if (stop.actualArrival) return false;
  if (stop.locationCode === from && (stop.expectedDeparture || stop.scheduledDeparture))
    return true;
  return !stop.scheduledArrival && !stop.expectedArrival;
}

export function railStops(stops: Movement[], from?: string, cancelled = false): JourneyStop[] {
  let previous: { name: string; delay: number } | undefined;
  return stops.map((stop) => {
    const leaving = isDeparture(stop, from);
    const scheduled = leaving ? stop.scheduledDeparture : stop.scheduledArrival;
    const actual = leaving ? stop.actualDeparture : stop.actualArrival;
    const expected = leaving ? stop.expectedDeparture : stop.expectedArrival;
    const time = actual || (cancelled ? null : expected);
    const name = stop.locationFullName || stop.locationCode || "Unnamed stop";
    const delay = railDelaySeconds(scheduled, time);
    const delta =
      previous && delay !== null && Math.abs(delay - previous.delay) >= 60
        ? change(Math.round(delay / 60) - Math.round(previous.delay / 60), previous.name)
        : null;
    if (delay !== null) previous = { name, delay };
    return {
      sequence: stop.locationOrder,
      code: stop.locationCode,
      name,
      scheduled: scheduled && formatTime(scheduled),
      time: time && formatTime(time),
      label: actual ? (leaving ? "Left" : "Arrived") : "Expected",
      delay: delay === null ? null : Math.round(delay / 60),
      change: delta,
      note: stop.stopType,
    };
  });
}

export function busStops(journey: BusTripStops, now: number, stale: boolean) {
  let previous: string | undefined;
  let next: JourneyStop | undefined;
  const stops = [...journey.stops]
    .sort((a, b) => a.sequence - b.sequence)
    .map((stop): JourneyStop => {
      const live = journey.state === "LIVE" && !stop.skipped && stop.source !== "NONE";
      const reported = live && stop.source === "REPORTED";
      const position = live && stop.source === "POSITION";
      const row: JourneyStop = {
        sequence: stop.sequence,
        code: stop.stopId,
        name: stop.name,
        scheduled: tripTime(stop.scheduled),
        time: live && stop.expected ? tripTime(stop.expected) : null,
        label: "Expected",
        delay: live && !(position && stop.delayMinutes === 0) ? stop.delayMinutes : null,
        change: reported ? change(stop.changeMinutes, previous) : null,
        note: position
          ? positionLabel
          : live && stop.source === "CARRIED_FORWARD"
            ? "From an earlier stop"
            : null,
        skipped: stop.skipped,
      };
      if (reported) previous = stop.name;
      if (!next && !stale && live && stop.expected && Date.parse(stop.expected) >= now) next = row;
      return row;
    });
  return { stops, next };
}
