export interface BusRoute {
  feedVersionId: number;
  routeId: string;
  routeShortName: string | null;
  routeLongName: string | null;
  operatorName: string | null;
  isActive: boolean;
}

export interface BusHistoryPoint {
  bucket: string;
  avgDelaySeconds: number;
  maxDelaySeconds: number;
  p95DelaySeconds: number;
  onTimePct: number;
  earlyCount: number;
  lateCount: number;
  sampleCount: number;
  lastUpdated: string;
}

export interface BusStopStats {
  feedVersionId: number;
  stopId: string;
  stopName: string;
  avgDelaySeconds: number;
  p95DelaySeconds: number;
  maxDelaySeconds: number;
  onTimePct: number;
  sampleCount: number;
}

export interface BusStopDelay {
  tripId: string | null;
  tripInstanceKey: string;
  stopId: string | null;
  stopName: string | null;
  stopSequence: number | null;
  headsign: string | null;
  delaySeconds: number | null;
  expectedTime: string | null;
  scheduleRelationship: string | null;
  lastUpdated: string;
}

export interface BusJourney {
  feedVersionId: number;
  tripInstanceKey: string;
  tripId: string | null;
  routeId: string | null;
  headsign: string | null;
  firstObserved: string;
  lastObserved: string;
  stopCount: number;
}

export type BusHistoryKind = "delays" | "stopRankings" | "journeys";

// mirrors HistoryKind::paid_max_hours in api/src/schema/bus_history.rs, the API
// clamps anything longer so a mismatch only offers a window it will shorten
const PAID_MAX_HOURS: Record<BusHistoryKind, number> = {
  delays: 2160,
  stopRankings: 72,
  journeys: 168,
};
const PUBLIC_MAX_HOURS = 72;
const HOURLY_RESOLUTION_MAX_HOURS = 168;

export function busHistoryMaxHours(role: string | undefined, kind: BusHistoryKind) {
  return role === "coffee" || role === "pro" || role === "admin"
    ? PAID_MAX_HOURS[kind]
    : PUBLIC_MAX_HOURS;
}

export function busHistoryRanges(maxHours: number) {
  return [
    { value: 6, label: "6 hours" },
    { value: 24, label: "24 hours" },
    { value: 72, label: "3 days" },
    { value: 168, label: "7 days" },
    { value: 720, label: "30 days" },
    { value: 2160, label: "90 days" },
  ].filter((range) => range.value <= maxHours);
}

// the API only returns hourly buckets for up to a week
export function busHistoryResolution(hours: number) {
  return hours > HOURLY_RESOLUTION_MAX_HOURS ? "DAY" : "HOUR";
}

// weights each bucket by its observations so quiet hours don't skew the totals
export function summarizeBusHistory(points: BusHistoryPoint[]) {
  let sampleCount = 0;
  let weightedDelay = 0;
  let weightedOnTime = 0;
  let maxDelaySeconds = -Infinity;
  for (const point of points) {
    const samples = point.sampleCount;
    sampleCount += samples;
    weightedDelay += point.avgDelaySeconds * samples;
    weightedOnTime += point.onTimePct * samples;
    if (point.maxDelaySeconds > maxDelaySeconds) maxDelaySeconds = point.maxDelaySeconds;
  }
  if (sampleCount === 0) {
    return { sampleCount, avgDelaySeconds: null, onTimePct: null, maxDelaySeconds: null };
  }
  return {
    sampleCount,
    avgDelaySeconds: weightedDelay / sampleCount,
    onTimePct: weightedOnTime / sampleCount,
    maxDelaySeconds,
  };
}

export function busRoutePath(feedVersionId: number, routeId: string) {
  return `/buses/routes/${feedVersionId}/${encodeURIComponent(routeId)}`;
}

export function busStopPath(feedVersionId: number, stopId: string) {
  return `/buses/stops/${feedVersionId}/${encodeURIComponent(stopId)}`;
}

// the route is part of the link because the archive is only searchable by route
export function busJourneyPath(feedVersionId: number, routeId: string, tripInstanceKey: string) {
  return `${busRoutePath(feedVersionId, routeId)}/journeys/${encodeURIComponent(tripInstanceKey)}`;
}
