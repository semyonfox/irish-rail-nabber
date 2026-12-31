import { describe, expect, test } from "vite-plus/test";
import { movedTo } from "./paths";

describe("old links", () => {
  test.each([
    ["/stations", "?station=GALWY", "/stop/rail/GALWY"],
    ["/stations/", "?station=GALWY", "/stop/rail/GALWY"],
    ["/stations", "", "/?find="],
    ["/history", "", "/data?mode=rail"],
    ["/analytics/", "", "/data?mode=rail&view=compare"],
    ["/buses", "", "/?mode=bus"],
    [
      "/buses/published",
      "?operator=Dublin+Bus&year=2024",
      "/data?operator=Dublin+Bus&year=2024&view=nta",
    ],
  ])("%s%s opens %s", (path, search, next) => {
    expect(movedTo(path, search)).toBe(next);
  });

  test("a bus stop's history opens the stop", () => {
    expect(movedTo("/buses/stops/130/8460B5255801", "", "8460B5255801")).toBe(
      "/stop/bus/8460B5255801",
    );
  });
});
