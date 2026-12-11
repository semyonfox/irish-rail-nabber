import { describe, expect, test } from "vite-plus/test";

import { canPollNow, shouldIssuePoll } from "./usePollingQuery";

describe("poll gate", () => {
  test("skips a hidden, offline or in-flight poll", () => {
    expect(canPollNow({ visible: true, online: true, busy: false })).toBe(true);
    expect(canPollNow({ visible: false, online: true, busy: false })).toBe(false);
    expect(canPollNow({ visible: true, online: false, busy: false })).toBe(false);
    expect(canPollNow({ visible: true, online: true, busy: true })).toBe(false);
  });

  test("collapses a resume that lands on top of a timer", () => {
    expect(shouldIssuePoll(1_000, 1_200)).toBe(false);
    expect(shouldIssuePoll(1_000, 1_500)).toBe(true);
    expect(shouldIssuePoll(0, 1_000)).toBe(true);
  });
});
