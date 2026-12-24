import type { TripTrain } from "../graphql/trip";
import { dayLabel, tripTime } from "./trip";

export const days = { WEEKDAY: "weekdays", SATURDAY: "Saturdays", SUNDAY: "Sundays" };

export function arrivalAdvice(
  train: TripTrain,
  deadline: string | undefined,
  stale: boolean,
  now: number,
) {
  const { arriveBy, usual, expectedArrival, departureDelayMinutes, arrivalDelayMinutes, trouble } =
    train;
  if (train.state === "CANCELLED" || train.state === "ARRIVED") return null;
  const warning =
    trouble && !stale && Date.parse(trouble.until) > now
      ? `Trains are losing time between ${trouble.fromName} and ${trouble.toName}.`
      : undefined;
  if (!deadline) return warning ? { label: warning, tone: "neutral" } : null;
  if (
    Date.parse(deadline) - Date.parse(train.scheduledArrival) > 6 * 3_600_000 ||
    (stale && (!arriveBy?.runs || arriveBy.basis === "LIVE"))
  )
    return null;

  const afterDeadline = expectedArrival && Date.parse(expectedArrival) > Date.parse(deadline);
  const late = (departureDelayMinutes ?? 0) > 5 || (arrivalDelayMinutes ?? 0) > 5;
  const priority = afterDeadline
    ? "Expected after your deadline"
    : late
      ? "Already running late"
      : null;

  if (warning && (!arriveBy?.runs || arriveBy.inTime / arriveBy.runs >= 0.75)) {
    const message = `${warning} We can't say if you'll make it.`;
    return {
      label: priority ?? message,
      warning: priority ? message : undefined,
      tone: "warn",
      veryLikely: false,
    };
  }
  if (!arriveBy?.runs) {
    return priority
      ? { label: priority, tone: "warn" }
      : { label: "Not enough data to judge.", tone: "neutral" };
  }

  const { inTime, runs, basis } = arriveBy;
  const share = inTime / runs;
  const count =
    basis === "LIVE"
      ? `In time on ${inTime} of ${runs} similar runs`
      : `In time on ${inTime} of its last ${runs} ${usual ? days[usual.dayKind] : "runs"}`;

  if (basis === "USUAL" && priority) {
    return {
      label: priority,
      count,
      warning,
      tone: "warn",
      veryLikely: false,
      historicalOnly: true,
    };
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
    warning,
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
