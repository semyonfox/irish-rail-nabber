import type { TripTrain } from "../graphql/trip";
import { dayLabel, tripTime } from "./trip";

export const days = { WEEKDAY: "weekdays", SATURDAY: "Saturdays", SUNDAY: "Sundays" };

const chances = {
  VERY_LIKELY: { label: "Very likely in time", tone: "ok" },
  PROBABLE: { label: "Probably in time", tone: "ok" },
  EITHER_WAY: { label: "Could go either way", tone: "warn" },
  UNLIKELY: { label: "Probably late", tone: "bad" },
} as const;

interface Advice {
  label: string;
  tone: string;
  count?: string;
  warning?: string;
  veryLikely?: boolean;
  historicalOnly?: boolean;
}

export function arrivalAdvice(
  train: TripTrain,
  deadline: string | undefined,
  stale: boolean,
  now: number,
): Advice | null {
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
    (stale && (!arriveBy || arriveBy.basis === "LIVE"))
  )
    return null;

  const afterDeadline = expectedArrival && Date.parse(expectedArrival) > Date.parse(deadline);
  const late = Math.max(departureDelayMinutes ?? 0, arrivalDelayMinutes ?? 0) > 5;
  const priority = afterDeadline
    ? "Expected after your deadline"
    : late
      ? "Already running late"
      : null;

  if (warning && (!arriveBy || chances[arriveBy.chance].tone === "ok")) {
    const message = `${warning} We can't say if you'll make it.`;
    return {
      label: priority ?? message,
      warning: priority ? message : undefined,
      tone: "warn",
    };
  }
  if (!arriveBy) {
    return {
      label: priority ?? "Not enough data to judge.",
      tone: priority ? "warn" : "neutral",
    };
  }

  const { inTime, runs, basis, chance } = arriveBy;
  const compared =
    basis === "LIVE"
      ? `${runs} similar runs`
      : `its last ${runs} ${usual ? days[usual.dayKind] : "runs"}`;
  const count = `In time on ${inTime} of ${compared}`;

  const verdict =
    basis === "USUAL" && priority
      ? { label: priority, tone: "warn", historicalOnly: true }
      : { ...chances[chance], veryLikely: chance === "VERY_LIKELY" };
  return { ...verdict, count, warning };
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
