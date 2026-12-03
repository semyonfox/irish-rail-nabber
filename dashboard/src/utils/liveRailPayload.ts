import type { RailBoardEvent } from "../components/NetworkStats";
import type { LiveTrain } from "../components/TrainMap";

interface RailFeedStatus {
  endpoint: string;
  lastSuccessAt: string | null;
  stale: boolean;
}

export interface LiveRailOverviewData {
  liveTrains: LiveTrain[];
  countryBoard: RailBoardEvent[];
  railFeedStatus: RailFeedStatus[] | null;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isNullableString(value: unknown): value is string | null {
  return value === null || typeof value === "string";
}

function isNullableNumber(value: unknown): value is number | null {
  return value === null || (typeof value === "number" && Number.isFinite(value));
}

function isLiveTrain(value: unknown): value is LiveTrain {
  return (
    isRecord(value) &&
    typeof value.trainCode === "string" &&
    isNullableString(value.trainDate) &&
    isNullableNumber(value.latitude) &&
    isNullableNumber(value.longitude) &&
    isNullableString(value.trainStatus) &&
    isNullableString(value.direction) &&
    isNullableString(value.trainType) &&
    isNullableString(value.fetchedAt)
  );
}

function isRailBoardEvent(value: unknown): value is RailBoardEvent {
  return (
    isRecord(value) &&
    (value.lateMinutes === null ||
      (typeof value.lateMinutes === "number" && Number.isInteger(value.lateMinutes)))
  );
}

function isRailFeedStatus(value: unknown): value is RailFeedStatus {
  return (
    isRecord(value) &&
    typeof value.endpoint === "string" &&
    (value.lastSuccessAt === null ||
      (typeof value.lastSuccessAt === "string" &&
        Number.isFinite(Date.parse(value.lastSuccessAt)))) &&
    typeof value.stale === "boolean"
  );
}

export function parseLiveRailPayload(json: string): LiveRailOverviewData | undefined {
  let value: unknown;
  try {
    value = JSON.parse(json);
  } catch {
    return undefined;
  }

  if (
    isRecord(value) &&
    Array.isArray(value.liveTrains) &&
    value.liveTrains.every(isLiveTrain) &&
    Array.isArray(value.countryBoard) &&
    value.countryBoard.every(isRailBoardEvent) &&
    (value.railFeedStatus == null ||
      (Array.isArray(value.railFeedStatus) && value.railFeedStatus.every(isRailFeedStatus)))
  ) {
    return {
      liveTrains: value.liveTrains,
      countryBoard: value.countryBoard,
      railFeedStatus: value.railFeedStatus ?? null,
    };
  }
}
