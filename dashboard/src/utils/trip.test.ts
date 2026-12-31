import { arrivalAdvice, arrivalWindow } from "./arriveBy";
import { expect, test } from "vite-plus/test";
import { busEstimate, busStatus } from "./tripBus";
import { busStops, railStops, type Movement } from "./journeyStops";
import type { BusTripStop, TripBus, TripTrain } from "../graphql/trip";
import {
  arrivalDeadline,
  dayLabel,
  defaultDirection,
  heustonNotice,
  departure,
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
  arrivalDelayMinutes: 12,
  arrivalRange: null,
  arriveBy: null,
  trouble: null,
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

test("only flags an overdue Heuston arrival after a Park West report", () => {
  const run = { ...train, lastLocation: "Departed Park West and Cherry Orchard" };
  const at = Date.parse("2026-07-15T00:42:00Z");
  expect(heustonNotice(run, "HSTON", at + 1)).toBe(
    "Last reported at Park West. Arrival at Heuston unconfirmed.",
  );
  expect(heustonNotice(run, "HSTON", at - 1)).toBeNull();
  expect(heustonNotice({ ...run, expectedArrival: null }, "HSTON", at + 1)).toBeNull();
  expect(heustonNotice(run, "HSTON", at + 1, "PWESF")).toContain("unconfirmed");
  expect(heustonNotice(run, "HSTON", at + 1, "KISHO")).toBeNull();
  expect(heustonNotice({ ...run, state: "ARRIVED" }, "HSTON", at + 1)).toBeNull();
  expect(heustonNotice(run, "KISHO", at + 1)).toBeNull();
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

test("keeps a recently passed Irish deadline for three hours, even across midnight", () => {
  const now = Date.parse("2026-12-24T09:01:00Z");
  const deadline = arrivalDeadline("09:00", now);
  expect(deadline).toBe("2026-12-24T09:00:00.000Z");
  const due = {
    ...train,
    scheduledArrival: "2026-12-24T09:05:00Z",
    expectedArrival: "2026-12-24T09:05:00Z",
    departureDelayMinutes: 0,
    arrivalDelayMinutes: 0,
    arriveBy: { inTime: 20, runs: 20, basis: "USUAL", chance: "VERY_LIKELY" },
  } satisfies TripTrain;
  expect(arrivalAdvice(due, deadline, false, now)?.label).toBe("Expected after your deadline");
  expect(arrivalDeadline("09:00", now + 179 * 60_000)).toBe(deadline);
  expect(arrivalDeadline("09:00", now + 180 * 60_000)).toBe("2026-12-25T09:00:00.000Z");
  expect(arrivalDeadline("00:30", Date.parse("2026-12-24T01:00:00Z"))).toBe(
    "2026-12-24T00:30:00.000Z",
  );
  expect(arrivalDeadline("23:30", Date.parse("2026-12-24T01:00:00Z"))).toBe(
    "2026-12-23T23:30:00.000Z",
  );
});

test("resolves Irish deadlines in summer, winter and on both clock-change days", () => {
  expect(arrivalDeadline("00:30", Date.parse("2026-07-14T20:00:00Z"))).toBe(
    "2026-07-14T23:30:00.000Z",
  );
  expect(arrivalDeadline("09:00", Date.parse("2026-12-24T17:00:00Z"))).toBe(
    "2026-12-25T09:00:00.000Z",
  );
  expect(arrivalDeadline("09:00", Date.parse("2026-03-28T17:00:00Z"))).toBe(
    "2026-03-29T08:00:00.000Z",
  );
  expect(arrivalDeadline("01:30", Date.parse("2026-03-29T00:00:00Z"))).toBeUndefined();
  expect(arrivalDeadline("01:30", Date.parse("2026-10-25T00:45:00Z"))).toBe(
    "2026-10-25T00:30:00.000Z",
  );
  expect(arrivalDeadline("00:30", Date.parse("2026-03-29T03:00:00Z"))).toBe(
    "2026-03-29T00:30:00.000Z",
  );
  expect(arrivalDeadline("00:30", Date.parse("2026-10-25T03:00:00Z"))).toBe(
    "2026-10-26T00:30:00.000Z",
  );
  expect(arrivalDeadline("24:00", Date.parse("2026-12-24T12:00:00Z"))).toBeUndefined();
});

const beforeDeparture = Date.parse(train.scheduledDeparture) - 60_000;

test.each([
  ["VERY_LIKELY", "Very likely in time"],
  ["PROBABLE", "Probably in time"],
  ["EITHER_WAY", "Could go either way"],
  ["UNLIKELY", "Probably late"],
] as const)("words the API's %s without working it out from the count", (chance, label) => {
  const live: TripTrain = { ...train, arriveBy: { inTime: 15, runs: 20, basis: "LIVE", chance } };
  expect(
    arrivalAdvice(live, train.expectedArrival ?? train.scheduledArrival, false, beforeDeparture),
  ).toMatchObject({
    label,
    count: "In time on 15 of 20 similar runs",
  });
});

test("omits deadlines over six hours after scheduled arrival, including missing evidence", () => {
  const strong = {
    ...train,
    arriveBy: { inTime: 20, runs: 20, basis: "LIVE", chance: "VERY_LIKELY" },
  } satisfies TripTrain;
  const sixHours = Date.parse(train.scheduledArrival) + 6 * 3_600_000;
  expect(
    arrivalAdvice(strong, new Date(sixHours).toISOString(), false, beforeDeparture)?.veryLikely,
  ).toBe(true);
  const later = new Date(sixHours + 60_000).toISOString();
  expect(arrivalAdvice(strong, later, false, beforeDeparture)).toBeNull();
  expect(arrivalAdvice(train, later, false, beforeDeparture)).toBeNull();
});

test("a usual record allows five minutes of delay unless the estimate misses the deadline", () => {
  const usual: TripTrain = {
    ...train,
    arriveBy: { inTime: 20, runs: 20, basis: "USUAL", chance: "VERY_LIKELY" },
    usual: { runs: 20, over10: 0, dayKind: "WEEKDAY" },
  };
  const later = "2026-07-15T01:00:00Z";
  expect(arrivalAdvice(usual, later, false, beforeDeparture)).toMatchObject({
    label: "Already running late",
  });
  const punctual = { ...usual, departureDelayMinutes: 0, arrivalDelayMinutes: 0 };
  expect(arrivalAdvice(punctual, train.scheduledArrival, false, beforeDeparture)).toMatchObject({
    label: "Expected after your deadline",
  });
  expect(
    arrivalAdvice({ ...punctual, departureDelayMinutes: 6 }, later, false, beforeDeparture)?.label,
  ).toBe("Already running late");
  expect(
    arrivalAdvice({ ...punctual, arrivalDelayMinutes: 5 }, later, false, beforeDeparture),
  ).toMatchObject({
    count: "In time on 20 of its last 20 weekdays",
    veryLikely: true,
  });
});

test("stale live times hide both the range and the similar-run verdict", () => {
  const live: TripTrain = {
    ...train,
    arriveBy: { inTime: 41, runs: 52, basis: "LIVE", chance: "PROBABLE" },
    arrivalRange: { earliest: "2026-07-15T00:38:00Z", latest: "2026-07-15T00:47:00Z", runs: 52 },
  };
  const now = Date.parse(train.scheduledDeparture);
  expect(arrivalWindow(live, now, false)).toBe("Likely 01:38 to 01:47 · 52 similar runs");
  expect(arrivalWindow(live, now, true)).toBeNull();
  expect(arrivalAdvice(live, train.scheduledArrival, true, now)).toBeNull();
});

test("uses a fresh estimate even when there are no comparable runs", () => {
  expect(arrivalAdvice(train, train.scheduledArrival, false, beforeDeparture)?.label).toBe(
    "Expected after your deadline",
  );
  const scheduled = {
    ...train,
    expectedArrival: null,
    departureDelayMinutes: null,
    arrivalDelayMinutes: null,
  };
  expect(arrivalAdvice(scheduled, train.scheduledArrival, false, beforeDeparture)?.label).toBe(
    "Not enough data to judge.",
  );
});

const affected: TripTrain = {
  ...train,
  departureDelayMinutes: 0,
  arrivalDelayMinutes: 0,
  expectedDeparture: train.scheduledDeparture,
  expectedArrival: train.scheduledArrival,
  trouble: {
    fromName: "Raheny",
    toName: "Killester",
    trains: 3,
    lostMinutes: 4,
    until: train.scheduledDeparture,
  },
};
const warning = "Trains are losing time between Raheny and Killester.";
const deadline = "2026-07-15T01:00:00Z";

test("explains a withheld verdict and only names the stretch without a deadline", () => {
  expect(arrivalAdvice(affected, deadline, false, beforeDeparture)).toMatchObject({
    label: `${warning} We can't say if you'll make it.`,
    tone: "warn",
  });
  expect(arrivalAdvice(affected, undefined, false, beforeDeparture)?.label).toBe(warning);
  expect(arrivalAdvice(affected, undefined, true, beforeDeparture)).toBeNull();
  expect(arrivalAdvice(affected, deadline, true, beforeDeparture)).toBeNull();
  expect(
    arrivalAdvice(affected, undefined, false, Date.parse(train.scheduledDeparture)),
  ).toBeNull();
  expect(
    arrivalAdvice({ ...affected, state: "CANCELLED" }, deadline, false, beforeDeparture),
  ).toBeNull();
  expect(
    arrivalAdvice({ ...affected, state: "ARRIVED" }, deadline, false, beforeDeparture),
  ).toBeNull();
});

test("keeps lower counts but never marks a train with active trouble as the last good option", () => {
  const counted: TripTrain = {
    ...affected,
    arriveBy: { inTime: 14, runs: 20, basis: "LIVE", chance: "EITHER_WAY" },
  };
  expect(arrivalAdvice(counted, deadline, false, beforeDeparture)).toMatchObject({
    label: "Could go either way",
    count: "In time on 14 of 20 similar runs",
    warning,
  });
  const positive: TripTrain = {
    ...affected,
    arriveBy: { inTime: 19, runs: 20, basis: "USUAL", chance: "VERY_LIKELY" },
  };
  expect(arrivalAdvice(positive, deadline, false, beforeDeparture)?.veryLikely).toBeFalsy();
  expect(
    arrivalAdvice(positive, deadline, false, Date.parse(train.scheduledDeparture))?.veryLikely,
  ).toBe(true);
});

test("puts today's delay first when trouble has removed the count", () => {
  const late = { ...train, trouble: affected.trouble };
  expect(arrivalAdvice(late, deadline, false, beforeDeparture)?.label).toBe("Already running late");
  expect(arrivalAdvice(late, train.scheduledArrival, false, beforeDeparture)?.label).toBe(
    "Expected after your deadline",
  );
});

const bus: TripBus = {
  tripId: "404-1",
  operatorName: "Bus Éireann",
  operatorHasLive: true,
  serviceDate: "2026-07-14",
  routeShortName: "404",
  headsign: "Newcastle",
  destination: "Newcastle",
  state: "LIVE",
  scheduledDeparture: "2026-07-14T16:35:00Z",
  expectedDeparture: "2026-07-14T16:45:00Z",
  departureDelayMinutes: 10,
  departureSource: "REPORTED",
  scheduledArrival: "2026-07-14T16:55:00Z",
  expectedArrival: "2026-07-14T17:05:00Z",
  arrivalDelayMinutes: 10,
  arrivalSource: "CARRIED_FORWARD",
  lastSeenAt: "2026-07-14T15:59:00Z",
  tracked: false,
};

test("distinguishes a reported bus delay from an earlier stop or no evidence", () => {
  const now = Date.parse("2026-07-14T16:20:00Z");
  expect(busStatus(bus, now, false)?.label).toBe("10 min late");
  const carried: TripBus = { ...bus, departureSource: "CARRIED_FORWARD" };
  expect(busStatus(carried, now, false)?.label).toBe("10 min late from an earlier stop");
  expect(busStatus(carried, now, true)?.label).toBe(
    "Last reported 10 min late from an earlier stop",
  );
  const zero = { ...bus, departureDelayMinutes: 0, expectedDeparture: bus.scheduledDeparture };
  expect(busStatus(zero, now, false)?.label).toBe("No delay reported");
  const gps: TripBus = { ...zero, departureSource: "POSITION" };
  expect(busStatus(gps, now, false)?.label).toBe("Estimated on time");
  expect(busStatus({ ...bus, departureSource: "POSITION" }, now, true)?.label).toBe(
    "Last estimate 10 min late",
  );
  expect(busStatus({ ...zero, tracked: true }, now, true)?.label).toBe("Live time out of date");
  expect(
    busStatus(
      { ...bus, departureSource: "NONE", expectedDeparture: null, departureDelayMinutes: null },
      now,
      false,
    )?.label,
  ).toBe("No delay reported");
});

test("only treats a bus arrival as an estimate when there is a usable report", () => {
  const now = Date.parse(bus.scheduledDeparture);
  const zero = { ...bus, expectedArrival: bus.scheduledArrival, arrivalDelayMinutes: 0 };
  expect(busEstimate(zero, "arrival", now)).toBeNull();
  expect(busEstimate({ ...zero, arrivalSource: "POSITION" }, "arrival", now)).toBe(
    bus.scheduledArrival,
  );
  expect(busEstimate({ ...zero, tracked: true }, "arrival", now)).toBe(bus.scheduledArrival);
  expect(busEstimate({ ...bus, arrivalSource: "NONE" }, "arrival", now)).toBeNull();
  expect(busEstimate({ ...bus, arrivalSource: "REPORTED" }, "arrival", now)).toBe(
    bus.expectedArrival,
  );
  expect(busEstimate(bus, "arrival", now)).toBe(bus.expectedArrival);
});

test("uses scheduled bus times beyond 45 minutes but always shows cancellations", () => {
  const now = Date.parse("2026-07-14T15:50:00Z");
  expect(busStatus(bus, now, false)?.label).toBe("10 min late");
  expect(departure(bus, now)).toBe(bus.expectedDeparture);
  expect(busStatus(bus, now - 1, false)).toBeNull();
  expect(departure(bus, now - 1)).toBe(bus.scheduledDeparture);
  const cancelled: TripBus = { ...bus, state: "CANCELLED" };
  expect(busStatus(cancelled, now - 1, false)?.label).toBe("Cancelled");
  const board = tripBoard([bus, cancelled], now);
  expect(board.cancellations).toEqual([cancelled]);
  expect(board.next).toBe(bus);
});

test("an unreported timetable bus stays neutral even beyond the live window", () => {
  const scheduled: TripBus = {
    ...bus,
    state: "SCHEDULED",
    lastSeenAt: null,
    expectedDeparture: null,
    expectedArrival: null,
    departureDelayMinutes: null,
    departureSource: "NONE",
    arrivalDelayMinutes: null,
    arrivalSource: "NONE",
  };
  const time = Date.parse(scheduled.scheduledDeparture);
  expect(busStatus(scheduled, time, false)).toEqual({ label: "Timetable only", tone: "neutral" });
  expect(busStatus({ ...scheduled, operatorHasLive: false }, time - 3_600_000, true)?.label).toBe(
    "Timetable only",
  );
});

test("train changes use actual times across midnight and ignore changes under a minute", () => {
  const origin: Movement = {
    locationCode: "ATHLN",
    locationFullName: "Athlone",
    locationOrder: 1,
    locationType: "O",
    trainOrigin: "Athlone",
    trainDestination: "Dublin",
    scheduledArrival: "00:00:00",
    scheduledDeparture: "23:55:00",
    actualArrival: null,
    actualDeparture: "00:00:40",
    expectedArrival: null,
    expectedDeparture: "23:57:00",
  };
  const middle = {
    ...origin,
    locationCode: "CLARA",
    locationFullName: "Clara",
    locationOrder: 2,
    locationType: "S",
    scheduledArrival: "00:10:00",
    actualArrival: "00:15:00",
    actualDeparture: null,
  };
  const end = {
    ...middle,
    locationCode: "HSTON",
    locationFullName: "Dublin",
    locationOrder: 3,
    locationType: "D",
    scheduledArrival: "01:00:00",
    scheduledDeparture: "00:00:00",
    actualArrival: null,
    expectedArrival: "01:04:00",
  };
  const rows = railStops([origin, middle, end]);
  expect(rows[0]).toMatchObject({ label: "Left", time: "00:00", change: null });
  expect(rows[1]).toMatchObject({ label: "Arrived", time: "00:15", change: null });
  expect(rows[2]).toMatchObject({ label: "Expected", delay: 4, change: "−1 since Clara" });
  expect(railStops([origin, end])[1].change).toBe("−2 since Athlone");
  const cancelled = railStops([origin, middle, end], "ATHLN", true);
  expect(cancelled[1]).toEqual(rows[1]);
  expect(cancelled[2]).toMatchObject({ scheduled: "01:00", time: null, delay: null, change: null });
});

test("bus changes refer to the previous report, skipping predictions carried forward and missed stops", () => {
  const first: BusTripStop = {
    stopId: "1",
    name: "Eyre Square",
    sequence: 1,
    scheduled: "2026-07-14T16:00:00Z",
    expected: "2026-07-14T16:03:00Z",
    delayMinutes: 3,
    source: "REPORTED",
    changeMinutes: null,
    skipped: false,
  };
  const stops: BusTripStop[] = [
    first,
    {
      ...first,
      stopId: "2",
      sequence: 2,
      name: "Cathedral",
      source: "CARRIED_FORWARD",
      expected: "2026-07-14T16:08:00Z",
    },
    { ...first, stopId: "3", sequence: 3, name: "Hospital", skipped: true },
    { ...first, stopId: "4", sequence: 4, name: "Road", source: "POSITION", changeMinutes: 2 },
    {
      ...first,
      stopId: "5",
      sequence: 5,
      name: "University",
      expected: "2026-07-14T16:12:00Z",
      delayMinutes: 5,
      changeMinutes: 2,
    },
  ];
  const now = Date.parse("2026-07-14T16:05:00Z");
  const journey = { ...bus, stops, liveStale: false };
  const list = busStops(journey, now, false);
  expect(list.next).toMatchObject({ name: "Cathedral", time: "17:08", change: null });
  expect(list.stops[2]).toMatchObject({ skipped: true, time: null, delay: null, change: null });
  expect(list.stops[3]).toMatchObject({ note: "Worked out from its position", change: null });
  expect(list.stops[4].change).toBe("+2 since Eyre Square");
  expect(busStops(journey, now, true).next).toBeUndefined();
  expect(busStops({ ...journey, state: "CANCELLED" }, now, false).stops[0].time).toBeNull();
});
