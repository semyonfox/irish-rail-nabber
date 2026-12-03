import { Kind, type DocumentNode } from "graphql";
import { describe, expect, test } from "vite-plus/test";

import { parseLiveRailPayload } from "../utils/liveRailPayload";
import { BUS_LIVE_OVERVIEW, BUS_SCHEDULED_ROUTE_SHAPES, LIVE_RAIL_OVERVIEW } from "./queries";

function rootFields(document: DocumentNode) {
  const operation = document.definitions.find(
    (definition) => definition.kind === Kind.OPERATION_DEFINITION,
  );
  if (!operation || operation.kind !== Kind.OPERATION_DEFINITION) return [];

  return operation.selectionSet.selections
    .filter((selection) => selection.kind === Kind.FIELD)
    .map((selection) => selection.name.value);
}

function childFields(document: DocumentNode, rootName: string) {
  const operation = document.definitions.find(
    (definition) => definition.kind === Kind.OPERATION_DEFINITION,
  );
  if (!operation || operation.kind !== Kind.OPERATION_DEFINITION) return [];

  const root = operation.selectionSet.selections.find(
    (selection) => selection.kind === Kind.FIELD && selection.name.value === rootName,
  );
  if (!root || root.kind !== Kind.FIELD) return [];

  return (
    root.selectionSet?.selections
      .filter((selection) => selection.kind === Kind.FIELD)
      .map((selection) => selection.name.value) ?? []
  );
}

describe("live overview operations", () => {
  test("fetches rail map, board and feed status in one operation", () => {
    expect(rootFields(LIVE_RAIL_OVERVIEW)).toEqual([
      "liveTrains",
      "countryBoard",
      "railFeedStatus",
    ]);
    expect(childFields(LIVE_RAIL_OVERVIEW, "liveTrains")).toContain("trainDate");
  });

  test("accepts rail stream snapshots with the fallback query's fields and nulls", () => {
    const train = {
      trainCode: "E123",
      trainDate: "2026-12-03",
      latitude: 53.27,
      longitude: -9.05,
      trainStatus: null,
      direction: null,
      trainType: null,
      fetchedAt: null,
    };
    const event = { lateMinutes: null };
    const feed = { endpoint: "getCurrentTrainsXML", lastSuccessAt: null, stale: true };
    expect(Object.keys(train).sort()).toEqual(childFields(LIVE_RAIL_OVERVIEW, "liveTrains").sort());
    expect(Object.keys(event)).toEqual(childFields(LIVE_RAIL_OVERVIEW, "countryBoard"));
    expect(Object.keys(feed)).toEqual(childFields(LIVE_RAIL_OVERVIEW, "railFeedStatus"));
    const snapshot = {
      liveTrains: [train],
      countryBoard: [event, { lateMinutes: 5 }],
      railFeedStatus: [feed],
    };
    expect(parseLiveRailPayload(JSON.stringify(snapshot))).toEqual(snapshot);
    expect(parseLiveRailPayload('{"liveTrains":[],"countryBoard":[]}')).toEqual({
      liveTrains: [],
      countryBoard: [],
      railFeedStatus: null,
    });
  });

  test("rejects malformed or partial rail stream snapshots", () => {
    for (const payload of [
      "<html>",
      '{"liveTrains":[]}',
      '{"liveTrains":[{"trainCode":"E123"}],"countryBoard":[]}',
      '{"liveTrains":[],"countryBoard":[{"lateMinutes":"5"}]}',
      '{"liveTrains":[],"countryBoard":[{"lateMinutes":1.5}]}',
      '{"liveTrains":[],"countryBoard":[],"railFeedStatus":[{"endpoint":"getAllStationsXML","lastSuccessAt":null,"stale":"false"}]}',
    ]) {
      expect(parseLiveRailPayload(payload)).toBeUndefined();
    }
  });

  test("fetches bus board, vehicles, live shapes and route delays in one operation", () => {
    expect(rootFields(BUS_LIVE_OVERVIEW)).toEqual([
      "busRealtimeStatus",
      "busStopBoard",
      "busVehicles",
      "busLiveRouteShapes",
      "busRouteDelays",
    ]);

    expect(childFields(BUS_LIVE_OVERVIEW, "busRealtimeStatus")).toEqual([
      "lastSuccessAt",
      "vehiclesLastSuccessAt",
      "tripUpdatesLastSuccessAt",
      "isLive",
    ]);

    const operation = BUS_LIVE_OVERVIEW.definitions.find(
      (definition) => definition.kind === Kind.OPERATION_DEFINITION,
    );
    const board =
      operation?.kind === Kind.OPERATION_DEFINITION
        ? operation.selectionSet.selections.find(
            (selection) => selection.kind === Kind.FIELD && selection.name.value === "busStopBoard",
          )
        : undefined;

    expect(board?.kind).toBe(Kind.FIELD);
    if (board?.kind === Kind.FIELD) {
      expect(board.directives?.map((directive) => directive.name.value)).toContain("include");
    }

    expect(childFields(BUS_LIVE_OVERVIEW, "busVehicles")).toEqual([
      "entityId",
      "vehicleId",
      "vehicleLabel",
      "tripId",
      "shapeId",
      "routeId",
      "routeShortName",
      "routeLongName",
      "operatorName",
      "headsign",
      "latitude",
      "longitude",
      "bearing",
      "speedMetersPerSecond",
      "currentStopSequence",
      "stopId",
      "currentStatus",
      "occupancyStatus",
      "sourceTimestamp",
      "fetchedAt",
    ]);
    expect(childFields(BUS_LIVE_OVERVIEW, "busLiveRouteShapes")).toEqual([
      "routeId",
      "routeShortName",
      "shapeId",
      "routeColor",
      "polyline",
    ]);
  });

  test("fetches a bounded scheduled route-map operation separately from live polling", () => {
    expect(rootFields(BUS_SCHEDULED_ROUTE_SHAPES)).toEqual(["busScheduledRouteShapes"]);
    expect(childFields(BUS_SCHEDULED_ROUTE_SHAPES, "busScheduledRouteShapes")).toEqual([
      "routeId",
      "routeShortName",
      "shapeId",
      "routeColor",
      "polyline",
    ]);
  });
});
