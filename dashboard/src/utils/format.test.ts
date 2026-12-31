import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, test } from "vite-plus/test";
import { DelayPill } from "../components/ui";
import { delayLabel, delayTone, shortDelay } from "./format";
test.each([
  [-2, "2 min early", "2 min early"],
  [-0.3, "On time", "On time"],
  [0, "On time", "On time"],
  [0.3, "On time", "On time"],
  [7, "+7 min", "7 min late"],
  [null, "Unknown", "Delay unknown"],
] as const)("delay %s has a color-independent description", (delay, visible, spoken) => {
  expect(shortDelay(delay)).toBe(visible);
  expect(delayLabel(delay)).toBe(spoken);
});

test("a precise delay describes the same fraction it shows", () => {
  const html = renderToStaticMarkup(createElement(DelayPill, { minutes: 0.3, precise: true }));
  expect(html).toContain("+0.3 min");
  expect(html).toContain("0.3 min late");
});

test("up to 5 minutes counts as to time and 15 is red", () => {
  expect([0, 5, 6, 14, 15].map(delayTone)).toEqual(["ok", "neutral", "warn", "warn", "bad"]);
});
