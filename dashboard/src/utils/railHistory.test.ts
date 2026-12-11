import { describe, expect, it } from "vite-plus/test";
import { aggregateHistory } from "./railHistory";
import type { StoredDelayPoint } from "./useHistorySync";

const sample: StoredDelayPoint[] = [
  {
    bucket: "2026-06-14T22:00:00Z",
    avgLateMinutes: 4,
    p95LateMinutes: 10,
    maxLateMinutes: 20,
    onTimePct: 80,
    eventCount: 100,
  },
  {
    bucket: "2026-06-15T08:00:00Z",
    avgLateMinutes: 2,
    p95LateMinutes: 6,
    maxLateMinutes: 12,
    onTimePct: 90,
    eventCount: 100,
  },
  {
    bucket: "2026-06-15T18:00:00Z",
    avgLateMinutes: 6,
    p95LateMinutes: 14,
    maxLateMinutes: 30,
    onTimePct: 70,
    eventCount: 300,
  },
  {
    bucket: "2026-06-17T09:00:00Z",
    avgLateMinutes: 1,
    p95LateMinutes: 3,
    maxLateMinutes: 5,
    onTimePct: 95,
    eventCount: 0,
  },
];

describe("aggregateHistory", () => {
  it("groups points by UTC day with event-weighted averages", () => {
    const result = aggregateHistory(sample, 0, "day");
    expect(result.map((point) => point.bucket)).toEqual([
      "2026-06-14T00:00:00",
      "2026-06-15T00:00:00",
      "2026-06-17T00:00:00",
    ]);
    expect(result[1]).toMatchObject({
      eventCount: 400,
      avgLateMinutes: 5,
      p95LateMinutes: 12,
      maxLateMinutes: 30,
      onTimePct: 75,
    });
    expect(result[2]).toMatchObject({
      eventCount: 0,
      avgLateMinutes: 0,
      p95LateMinutes: 0,
      maxLateMinutes: 5,
      onTimePct: 0,
    });
  });

  it("aligns weekly buckets to UTC Monday", () => {
    const result = aggregateHistory(sample, 0, "week");
    expect(result.map((point) => point.bucket)).toEqual([
      "2026-06-08T00:00:00",
      "2026-06-15T00:00:00",
    ]);
    expect(result[0].eventCount).toBe(100);
    expect(result[1].eventCount).toBe(400);
    expect(result[1].label).toMatch(/^Week of /);
  });

  it("filters out points older than the requested hour window", () => {
    const now = Date.parse("2026-06-17T12:00:00Z");
    const result = aggregateHistory(sample, 48, "hour", now);
    expect(result.map((point) => point.bucket)).toEqual([
      "2026-06-15T18:00:00Z",
      "2026-06-17T09:00:00Z",
    ]);
  });
});
