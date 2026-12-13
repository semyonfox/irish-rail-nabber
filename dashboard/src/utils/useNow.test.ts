import { describe, expect, test } from "vite-plus/test";

import { nextClockDelay } from "./useNow";

describe("visible clock", () => {
  test("wakes at the feed expiry when that is sooner than the interval", () => {
    expect(nextClockDelay(1_000, 60_000, 5_000)).toBe(4_000);
    expect(nextClockDelay(1_000, 60_000, 90_000)).toBe(60_000);
    expect(nextClockDelay(1_000, 60_000, 500)).toBe(60_000);
    expect(nextClockDelay(1_000, 1_000, null)).toBe(1_000);
  });
});
