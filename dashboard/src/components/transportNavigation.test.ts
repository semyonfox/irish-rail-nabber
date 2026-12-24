import { describe, expect, test } from "vite-plus/test";

import { transportLinks, transportModeForPath, transportModePath } from "./transportNavigation";

describe("transport navigation", () => {
  test.each(["/trip", "/", "/stations", "/analytics", "/history", "/chat"])(
    "treats %s as Rail",
    (pathname) => {
      expect(transportModeForPath(pathname)).toBe("rail");
    },
  );

  test("puts My trip before the live rail map", () => {
    expect(transportLinks.rail.slice(0, 2).map(({ label, to }) => [label, to])).toEqual([
      ["My trip", "/trip?mode=rail"],
      ["Live", "/"],
    ]);
  });

  test("keeps My trip open when switching modes and accepts old rail links", () => {
    expect(transportModeForPath("/trip", "?from=ATHLN&to=HSTON")).toBe("rail");
    expect(transportModeForPath("/trip", "?from=stopA&to=stopB&mode=bus")).toBe("bus");
    expect(transportModePath("/trip", "bus", "?mode=bus&from=a&to=b")).toBe(
      "/trip?mode=bus&from=a&to=b",
    );
    expect(transportModePath("/trip", "bus")).toBe("/trip?mode=bus");
    expect(transportModePath("/trip", "rail")).toBe("/trip?mode=rail");
  });

  test("keeps the bus deep link in Bus mode", () => {
    expect(transportModeForPath("/buses")).toBe("bus");
    expect(transportLinks.bus.map((link) => link.label)).toEqual([
      "My trip",
      "Live",
      "Stops",
      "Routes",
      "Network",
      "History",
    ]);
  });

  test.each(["/pricing", "/account", "/login"])(
    "leaves global route %s outside either transport mode",
    (pathname) => {
      expect(transportModeForPath(pathname)).toBeNull();
    },
  );
});

test.each([
  ["/", "bus", "/buses"],
  ["/buses", "rail", "/"],
  ["/stations", "bus", "/buses/stops"],
  ["/buses/stops", "rail", "/stations"],
  ["/analytics", "bus", "/buses/network"],
  ["/buses/network", "rail", "/analytics"],
  ["/history", "bus", "/buses/history"],
  ["/buses/history", "rail", "/history"],
  ["/chat", "bus", "/buses"],
  ["/buses/routes", "rail", "/"],
] as const)("switches %s to %s at %s", (path, mode, expected) => {
  expect(transportModePath(path, mode)).toBe(expected);
  expect(transportModeForPath(expected)).toBe(mode);
});
