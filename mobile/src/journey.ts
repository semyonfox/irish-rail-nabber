import type { BusTripStops, JourneyStop } from "./api";
import { positionLabel } from "./bus-trip";
import { tripTime } from "./trip";

export type Call = {
  order: number;
  id: string | null;
  name: string;
  scheduled: string | null;
  time: string | null;
  event: "Left" | "Arrived" | "Expected" | null;
  delay: number | null;
  change: { minutes: number; since: string } | null;
  skipped?: boolean;
  source?: string | null;
};

const seconds = (time: string) =>
  Number(time.slice(0, 2)) * 3600 +
  Number(time.slice(3, 5)) * 60 +
  Number(time.slice(6, 8));

// ADR-0005
function delaySeconds(scheduled: string | null, observed: string | null) {
  if (!scheduled || !observed) return null;
  const difference = seconds(observed) - seconds(scheduled);
  return ((difference + 43_200 + 86_400) % 86_400) - 43_200;
}

export function journeyCalls(
  stops: JourneyStop[],
  from?: string,
  cancelled = false,
) {
  const ordered = [...stops].sort((a, b) => a.locationOrder - b.locationOrder);
  let previous: { name: string; delay: number } | undefined;
  const calls = ordered.map((stop, index): Call => {
    // the api may fill the missing arrival at the origin and departure at
    // the terminus with 00:00:00
    const leaving =
      index === 0 ||
      (index < ordered.length - 1 &&
        (!!stop.actualDeparture ||
          (stop.locationCode === from && !stop.actualArrival)));
    const scheduled = leaving ? stop.scheduledDeparture : stop.scheduledArrival;
    const actual = leaving ? stop.actualDeparture : stop.actualArrival;
    const expected = cancelled
      ? null
      : leaving
        ? stop.expectedDeparture
        : stop.expectedArrival;
    const name = stop.locationFullName || stop.locationCode || "Unknown stop";
    const delay = delaySeconds(scheduled, actual ?? expected);
    const change =
      previous && delay !== null && Math.abs(delay - previous.delay) >= 60
        ? {
            minutes: Math.round(delay / 60) - Math.round(previous.delay / 60),
            since: previous.name,
          }
        : null;
    if (delay !== null) previous = { name, delay };
    return {
      order: stop.locationOrder,
      id: stop.locationCode,
      name,
      scheduled: scheduled?.slice(0, 5) ?? null,
      time: (actual ?? expected)?.slice(0, 5) ?? null,
      event: actual
        ? leaving
          ? "Left"
          : "Arrived"
        : expected
          ? "Expected"
          : null,
      delay: delay === null ? null : Math.round(delay / 60),
      change,
    };
  });

  if (cancelled) return { calls, position: -1, marker: "" };

  // some stops never report an actual time, so the furthest one reached wins
  const reached = calls.findLastIndex(
    (call) => call.event === "Left" || call.event === "Arrived",
  );
  const current = ordered.findLastIndex((stop) => stop.stopType === "C");
  const next = Math.max(
    reached + 1,
    ordered.findIndex((stop) => stop.stopType === "N"),
  );
  if (current >= 0 && current >= reached && calls[current].event !== "Left")
    return { calls, position: current, marker: "At station" };
  if (next >= calls.length)
    return { calls, position: reached, marker: "Arrived" };
  return {
    calls,
    position: next,
    marker: next === 0 ? "Leaves from" : "Next stop",
  };
}

export function busCalls(data: BusTripStops, now: number) {
  const ordered = [...data.stops].sort((a, b) => a.sequence - b.sequence);
  let previous: string | undefined;
  let position = -1;
  const calls = ordered.map((stop, index): Call => {
    const expected =
      data.state === "LIVE" && !stop.skipped && stop.source !== "NONE"
        ? stop.expected
        : null;
    const reported = expected && stop.source === "REPORTED";
    const change =
      reported && previous && stop.changeMinutes
        ? { minutes: stop.changeMinutes, since: previous }
        : null;
    if (reported) previous = stop.name;
    if (position === -1 && expected && Date.parse(expected) >= now)
      position = index;
    return {
      order: stop.sequence,
      id: stop.stopId,
      name: stop.name,
      scheduled: tripTime(stop.scheduled, now),
      time: expected && tripTime(expected, now),
      event: expected ? "Expected" : null,
      // zero from a position is an estimate, not a report of running on time
      delay:
        expected && !(stop.source === "POSITION" && stop.delayMinutes === 0)
          ? stop.delayMinutes
          : null,
      change,
      skipped: stop.skipped && data.state !== "CANCELLED",
      source: !expected
        ? null
        : stop.source === "POSITION"
          ? positionLabel
          : stop.source === "CARRIED_FORWARD"
            ? "From an earlier stop"
            : null,
    };
  });
  return { calls, position, marker: "Next predicted stop" };
}
