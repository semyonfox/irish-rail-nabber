import { expect, test } from "vite-plus/test";
import { defaultSettings, insideQuietHours, suggestedDays } from "./alertSettings";

test("only warns when quiet hours cover the whole window", () => {
  const quiet = { quietStartsAt: "22:00", quietEndsAt: "07:00" };
  const covered = (startsAt: string, endsAt: string) =>
    insideQuietHours({ startsAt, endsAt }, quiet);
  expect(covered("23:30", "01:00")).toBe(true);
  expect(covered("22:00", "07:00")).toBe(true);
  expect(covered("06:00", "07:30")).toBe(false);
  expect(covered("21:30", "23:00")).toBe(false);
  expect(covered("08:00", "06:00")).toBe(false);
});

test("suggests a window around the next departure in Irish time", () => {
  // 00:10 on Saturday 11 July in Dublin
  expect(defaultSettings("2026-07-10T23:10:00Z")).toMatchObject({
    days: [5],
    startsAt: "23:30",
    endsAt: "01:30",
  });
  expect(defaultSettings("2026-07-12T23:10:00Z").days).toEqual([1, 2, 3, 4, 7]);
  expect(defaultSettings("2026-07-10T23:30:00Z").days).toEqual([6]);
});

test("moves the suggested day when an edit takes the start across midnight", () => {
  const days = (startsAt: string) =>
    suggestedDays("2026-07-10T23:10:00Z", { startsAt, endsAt: "01:30" });
  expect(days("23:30")).toEqual([5]);
  expect(days("00:00")).toEqual([6]);
});
