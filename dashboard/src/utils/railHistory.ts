import type { StoredDelayPoint } from "./useHistorySync";

export type HistoryBucket = "hour" | "day" | "week";

export interface AggregatedHistoryPoint {
  bucket: string;
  label: string;
  avgLateMinutes: number;
  p95LateMinutes: number;
  maxLateMinutes: number;
  onTimePct: number;
  eventCount: number;
}

const MS_PER_DAY = 86_400_000;

const hourFormat = new Intl.DateTimeFormat("en-IE", {
  weekday: "short",
  hour: "2-digit",
  minute: "2-digit",
});

const dayFormat = new Intl.DateTimeFormat("en-IE", {
  day: "numeric",
  month: "short",
});

export function bucketLabel(value: string, bucket: HistoryBucket) {
  const date = new Date(value);
  if (bucket === "hour") return hourFormat.format(date);
  if (bucket === "week") return `Week of ${dayFormat.format(date)}`;
  return dayFormat.format(date);
}

interface BucketAccumulator {
  events: number;
  avgSum: number;
  p95Sum: number;
  onTimeSum: number;
  maxLate: number;
}

function accumulate(
  groups: Map<string | number, BucketAccumulator>,
  key: string | number,
  point: StoredDelayPoint,
) {
  const events = point.eventCount;
  const acc = groups.get(key);
  if (acc) {
    acc.events += events;
    acc.avgSum += point.avgLateMinutes * events;
    acc.p95Sum += point.p95LateMinutes * events;
    acc.onTimeSum += point.onTimePct * events;
    if (point.maxLateMinutes > acc.maxLate) acc.maxLate = point.maxLateMinutes;
  } else {
    groups.set(key, {
      events,
      avgSum: point.avgLateMinutes * events,
      p95Sum: point.p95LateMinutes * events,
      onTimeSum: point.onTimePct * events,
      maxLate: point.maxLateMinutes,
    });
  }
}

export function aggregateHistory(
  points: StoredDelayPoint[],
  hours: number,
  bucket: HistoryBucket,
  now = Date.now(),
): AggregatedHistoryPoint[] {
  const cutoff = hours === 0 ? 0 : now - hours * 60 * 60 * 1000;
  const groups = new Map<string | number, BucketAccumulator>();

  if (bucket === "hour") {
    for (const point of points) {
      if (cutoff > 0 && Date.parse(point.bucket) < cutoff) continue;
      accumulate(groups, point.bucket, point);
    }
  } else {
    for (const point of points) {
      const ms = Date.parse(point.bucket);
      if (Number.isNaN(ms) || (cutoff > 0 && ms < cutoff)) continue;
      const dayIndex = Math.floor(ms / MS_PER_DAY);
      const key = bucket === "day" ? dayIndex : dayIndex - ((((dayIndex + 3) % 7) + 7) % 7);
      accumulate(groups, key, point);
    }
  }

  const result: AggregatedHistoryPoint[] = [];
  for (const [key, acc] of groups) {
    const groupBucket =
      typeof key === "number" ? new Date(key * MS_PER_DAY).toISOString().slice(0, 19) : key;
    const events = acc.events;
    result.push({
      bucket: groupBucket,
      label: bucketLabel(groupBucket, bucket),
      avgLateMinutes: events === 0 ? 0 : acc.avgSum / events,
      p95LateMinutes: events === 0 ? 0 : acc.p95Sum / events,
      maxLateMinutes: acc.maxLate,
      onTimePct: events === 0 ? 0 : acc.onTimeSum / events,
      eventCount: events,
    });
  }
  return result;
}
