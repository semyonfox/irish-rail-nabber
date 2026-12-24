import { expect, test } from "vite-plus/test";
import type { TripTrain } from "../graphql/trip";
import {
  dayLabel,
  defaultDirection,
  nextDayNotice,
  trainStatus,
  tripBoard,
  tripTime,
} from "./trip";

const route = { from: "ATHLN", to: "HSTON" };
const train: TripTrain = {
  trainCode: "A101",
  trainDate: "2026-07-14",
  state: "LIVE",
  tracked: true,
  scheduledDeparture: "2026-07-14T23:05:00Z",
  expectedDeparture: "2026-07-14T23:17:00Z",
  departureDelayMinutes: 12,
  scheduledArrival: "2026-07-15T00:30:00Z",
  expectedArrival: "2026-07-15T00:42:00Z",
  lastLocation: null,
  lastSeenAt: null,
  usual: null,
};

test("the return trip starts at 13:00 in Ireland, including summer time", () => {
  expect(defaultDirection(route, Date.parse("2026-07-14T11:59:59Z"))).toEqual(route);
  expect(defaultDirection(route, Date.parse("2026-07-14T12:00:00Z"))).toEqual({
    from: "HSTON",
    to: "ATHLN",
  });
  expect(defaultDirection(route, Date.parse("2026-12-24T12:59:59Z"))).toEqual(route);
});

test("uses Dublin calendar days and times even when the service started yesterday", () => {
  expect(tripTime(train.scheduledDeparture)).toBe("00:05");
  expect(dayLabel(train.scheduledDeparture, Date.parse("2026-07-14T22:59:00Z"))).toBe("Tomorrow");
  expect(dayLabel(train.scheduledDeparture, Date.parse("2026-07-14T23:01:00Z"))).toBe("Today");
  expect(dayLabel("2026-10-25T23:30:00Z", Date.parse("2026-10-24T23:30:00Z"))).toBe("Today");
});

test("names the next running day across a gap in the timetable", () => {
  const now = Date.parse("2026-12-24T17:10:00Z");
  expect(nextDayNotice("2026-12-24T18:00:00Z", now)).toBeNull();
  expect(nextDayNotice("2026-12-25T09:00:00Z", now)).toContain("tomorrow");
  expect(nextDayNotice("2026-12-27T09:00:00Z", now)).toBe(
    "No more trains today. The next one is on Sunday 27 December.",
  );
});

test("keeps a cancellation above the next train, even if a delay changes the running order", () => {
  const cancelled: TripTrain = { ...train, state: "CANCELLED" };
  const earlier = { ...train, expectedDeparture: "2026-07-14T23:14:00Z" };
  const departed: TripTrain = { ...train, state: "DEPARTED" };
  const arrived: TripTrain = { ...train, state: "ARRIVED" };
  const expired: TripTrain = { ...train, state: "SCHEDULED", expectedDeparture: null };
  const board = tripBoard(
    [departed, arrived, expired, cancelled, train, earlier],
    Date.parse("2026-07-14T23:10:00Z"),
  );
  expect(board.cancellations).toEqual([cancelled]);
  expect(board.next).toBe(earlier);
  expect(board.later).toEqual([train]);
  expect(board.recent).toEqual([departed, arrived, expired]);

  const last = tripBoard([cancelled, departed], Date.parse("2026-07-14T23:10:00Z"));
  expect(last.next).toBeUndefined();
  expect(last.cancellations).toEqual([cancelled]);
});

test("uses the station board’s delay labels and colours", () => {
  expect(trainStatus({ ...train, departureDelayMinutes: 1 }, false)).toMatchObject({
    label: "+1 min",
    spoken: "1 min late",
    tone: "neutral",
  });
  expect(trainStatus(train, false)).toMatchObject({ label: "+12 min", tone: "warn" });
});

test("only claims on time for current, tracked live times", () => {
  const punctual = { ...train, departureDelayMinutes: 0 };
  const untracked = { ...punctual, tracked: false };
  expect(trainStatus(untracked, false)).toEqual({ label: "No delay reported", tone: "neutral" });
  expect(trainStatus(untracked, true).label).toBe("Live time out of date");
  expect(trainStatus(punctual, false).label).toBe("On time");
  expect(trainStatus(punctual, true).label).toBe("Live time out of date");
  expect(trainStatus(train, true).label).toBe("Last reported 12 min late");
  expect(trainStatus({ ...punctual, expectedDeparture: null }, false).label).toBe(
    "No live time yet",
  );
  expect(trainStatus({ ...punctual, expectedArrival: null }, false).label).toBe("No live time yet");
  expect(trainStatus({ ...train, state: "DEPARTED" }, false).label).toBe("Left at 00:17");
  expect(trainStatus({ ...train, state: "ARRIVED" }, false).label).toBe("Arrived at 01:42");
});
