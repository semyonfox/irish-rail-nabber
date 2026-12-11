import { describe, expect, test } from "vite-plus/test";

import {
  busFleetDrawKey,
  busVehicleKey,
  busVehicleRoute,
  humanizeGtfsValue,
  speedKmh,
  type BusVehicle,
} from "./busVehicles";

const vehicle: BusVehicle = {
  entityId: "entity-7",
  vehicleId: "vehicle-7",
  vehicleLabel: "Fleet 7",
  tripId: "trip-7",
  shapeId: "shape-7",
  routeId: "route-404",
  routeShortName: "404",
  routeLongName: "Oranmore to Eyre Square",
  operatorName: "Bus Éireann",
  headsign: "Eyre Square",
  latitude: 53.27,
  longitude: -9.05,
  bearing: 90,
  speedMetersPerSecond: 10,
  currentStopSequence: 12,
  stopId: "stop-12",
  currentStatus: "IN_TRANSIT_TO",
  occupancyStatus: "MANY_SEATS_AVAILABLE",
  sourceTimestamp: "2026-09-13T11:30:00Z",
  fetchedAt: "2026-09-13T11:30:01Z",
};

describe("bus vehicle display values", () => {
  test("uses feed identities before a coordinate fallback", () => {
    expect(busVehicleKey(vehicle)).toBe("vehicle-7");
    expect(busVehicleKey({ ...vehicle, vehicleId: null })).toBe("entity-7");
    expect(busVehicleKey({ ...vehicle, vehicleId: null, entityId: null, tripId: null })).toBe(
      "route-404:53.270000:-9.050000",
    );
  });

  test("formats route, state and speed for riders", () => {
    expect(busVehicleRoute(vehicle)).toBe("404");
    expect(humanizeGtfsValue(vehicle.currentStatus)).toBe("In transit to");
    expect(humanizeGtfsValue(vehicle.occupancyStatus)).toBe("Many seats available");
    expect(speedKmh(vehicle.speedMetersPerSecond)).toBe(36);
  });
});

describe("bus map redraw key", () => {
  test("ignores a repeated poll and changes when a bus moves or the selection changes", () => {
    const fleet = [vehicle, { ...vehicle, vehicleId: "vehicle-8", latitude: 53.28 }];
    const again = fleet.map((item) => ({ ...item, fetchedAt: "2026-09-13T11:31:00Z" }));
    const key = busFleetDrawKey(fleet, null, null, []);

    expect(busFleetDrawKey(again, null, null, [])).toBe(key);
    expect(busFleetDrawKey([{ ...fleet[0], latitude: 53.271 }, fleet[1]], null, null, [])).not.toBe(
      key,
    );
    expect(busFleetDrawKey(fleet, "vehicle-7", null, [])).not.toBe(key);
    expect(busFleetDrawKey(fleet, null, "route-404", ["trip-7"])).not.toBe(key);
  });
});
