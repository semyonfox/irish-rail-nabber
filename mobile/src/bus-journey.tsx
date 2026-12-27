import { useCallback } from "react";
import { View } from "react-native";

import type { TripBus } from "./api";
import { BusAttribution } from "./bus-stops";
import { operatorInfo } from "./bus-trip";
import { busCalls } from "./journey";
import { useApi } from "./session";
import { StopList } from "./stop-list";
import { tripTime } from "./trip";
import { Copy, Notice, Skeleton, useNow } from "./ui";
import { useResource } from "./use-resource";

export function BusJourney({
  bus,
  from,
  to,
}: {
  bus: TripBus;
  from: string;
  to: string;
}) {
  const api = useApi();
  const now = useNow();
  const { tripId, serviceDate } = bus;
  const load = useCallback(
    (signal: AbortSignal) => api.busTripStops(tripId, serviceDate, to, signal),
    [api, tripId, serviceDate, to],
  );
  const journey = useResource(load, { interval: 60_000 });
  const data = journey.data;
  const stale = !!data?.liveStale || !!journey.error;
  const state = data?.state ?? bus.state;
  const operator = operatorInfo(data ?? bus);
  return (
    <View style={{ gap: 12 }}>
      {state === "CANCELLED" ? (
        <Copy variant="section" tone="bad">
          Cancelled
        </Copy>
      ) : null}
      {state === "SCHEDULED" ? (
        <Copy variant="label" tone="secondary">
          Timetable only
        </Copy>
      ) : null}
      {state === "UNKNOWN" ? (
        <Copy variant="label" tone="secondary">
          Live status unavailable
        </Copy>
      ) : null}
      {journey.error ? (
        <Notice
          title={data ? "Showing the last known stops" : "Stops unavailable"}
          darken
          retry={journey.refresh}
        >
          {journey.error}
        </Notice>
      ) : null}
      {journey.kind === "loading" ? <Skeleton label="Loading stops" /> : null}
      {journey.kind === "ready" && data === undefined ? (
        <Notice title="Stops unavailable">
          This version of the service doesn&apos;t provide bus stops for a trip.
        </Notice>
      ) : null}
      {data?.liveStale && !journey.error ? (
        <Notice title="Stop times may be out of date" retry={journey.refresh}>
          {data.lastSeenAt
            ? `Last report: ${tripTime(data.lastSeenAt, now)}.`
            : "No live update received yet."}
        </Notice>
      ) : null}
      {data === null || data?.stops.length === 0 ? (
        <Notice title="No stops found" retry={journey.refresh}>
          No stops are available for this bus on this date.
        </Notice>
      ) : null}
      {data?.stops.length ? (
        <>
          {operator ? <Copy variant="label">{operator}</Copy> : null}
          {state === "LIVE" ? (
            <Copy variant="small" tone="secondary">
              {data.stops.some((stop) => stop.source === "POSITION")
                ? "Estimates use NTA forecasts or the bus’s position."
                : "Expected times are NTA predictions."}
            </Copy>
          ) : null}
          <StopList
            {...busCalls(data, now)}
            from={from}
            to={to}
            stale={stale}
            bus
          />
        </>
      ) : null}
      <BusAttribution />
    </View>
  );
}
