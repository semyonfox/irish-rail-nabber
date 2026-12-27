import { expect, test } from "vite-plus/test";
import { defaultSettings, insideQuietHours } from "./alertSettings";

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
    days: [6],
    startsAt: "23:30",
    endsAt: "01:30",
  });
});
