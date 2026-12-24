import type { TripTrain } from "../graphql/trip";
import { dayLabel, tripTime } from "./trip";

export const days = { WEEKDAY: "weekdays", SATURDAY: "Saturdays", SUNDAY: "Sundays" };

export function arrivalAdvice(train: TripTrain, deadline: string | undefined, stale: boolean) {
  const { arriveBy, usual, expectedArrival, departureDelayMinutes, arrivalDelayMinutes } = train;
  if (
    !deadline ||
    train.state === "CANCELLED" ||
    train.state === "ARRIVED" ||
    Date.parse(deadline) - Date.parse(train.scheduledArrival) > 6 * 3_600_000 ||
    (stale && arriveBy?.basis === "LIVE")
  )
    return null;
  if (!arriveBy?.runs) return { label: "Not enough data to judge.", tone: "neutral" };

  const { inTime, runs, basis } = arriveBy;
  const share = inTime / runs;
  const count =
    basis === "LIVE"
      ? `In time on ${inTime} of ${runs} similar runs`
      : `In time on ${inTime} of its last ${runs} ${usual ? days[usual.dayKind] : "runs"}`;

  if (basis === "USUAL") {
    const afterDeadline = expectedArrival && Date.parse(expectedArrival) > Date.parse(deadline);
    const late = (departureDelayMinutes ?? 0) > 5 || (arrivalDelayMinutes ?? 0) > 5;
    if (afterDeadline || late) {
      const label = afterDeadline ? "Expected after your deadline" : "Already running late";
      return { label, count, tone: "warn", veryLikely: false, historicalOnly: true };
    }
  }

  const label =
    share >= 0.95
      ? "Very likely in time"
      : share >= 0.75
        ? "Probably in time"
        : share >= 0.4
          ? "Could go either way"
          : "Probably late";
  return {
    label,
    count,
    tone: share >= 0.75 ? "ok" : share >= 0.4 ? "warn" : "bad",
    veryLikely: share >= 0.95,
    historicalOnly: false,
  };
}

export function arrivalWindow(train: TripTrain, now: number, stale: boolean) {
  const range = train.arrivalRange;
  if (!range || stale) return null;
  const day = dayLabel(train.expectedArrival ?? train.scheduledArrival, now);
  const label = (at: string) => {
    const date = dayLabel(at, now);
    return date === day ? tripTime(at) : `${tripTime(at)} ${date.toLowerCase()}`;
  };
  return `Likely ${label(range.earliest)} to ${label(range.latest)} · ${range.runs} similar runs`;
}
