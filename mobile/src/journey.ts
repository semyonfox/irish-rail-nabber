import type { JourneyStop } from "./api";

const minutes = (time: string) =>
  Number(time.slice(0, 2)) * 60 +
  Number(time.slice(3, 5)) +
  Number(time.slice(6, 8)) / 60;

// ADR-0005
function late(scheduled: string | null, observed: string | null) {
  if (!scheduled || !observed) return null;
  const difference = minutes(observed) - minutes(scheduled);
  return Math.round(((difference + 720 + 1440) % 1440) - 720);
}

// a journey starts with a departure and every later stop is an arrival. the
// api can fill the two times that don't exist, at each end, with 00:00:00
export function journeyCalls(stops: JourneyStop[]) {
  const calls = [...stops]
    .sort((a, b) => a.locationOrder - b.locationOrder)
    .map((stop, index) => {
      const scheduled =
        index === 0 ? stop.scheduledDeparture : stop.scheduledArrival;
      const actual = index === 0 ? stop.actualDeparture : stop.actualArrival;
      const expected =
        index === 0 ? stop.expectedDeparture : stop.expectedArrival;
      const time = actual ?? expected ?? scheduled;
      return {
        order: stop.locationOrder,
        name: stop.locationFullName || stop.locationCode || "Unknown stop",
        time: time?.slice(0, 5) ?? null,
        delay: late(scheduled, actual ?? expected),
        reached: actual != null || stop.actualDeparture != null,
        current: stop.stopType === "C",
        next: stop.stopType === "N",
      };
    });

  // some stops never report an actual time, so the furthest one reached wins
  const reached = calls.findLastIndex((call) => call.reached);
  const waiting = reached < 0 && calls[0]?.current;
  const next = waiting
    ? 0
    : Math.max(
        reached + 1,
        calls.findIndex((call) => call.next),
      );
  return { calls, next };
}
