import { useCallback } from "react";
import { View } from "react-native";

import { journeyCalls } from "./journey";
import { useApi } from "./session";
import { spokenDelay, StopList } from "./stop-list";
import { Copy, Notice, Skeleton } from "./ui";
import { useResource } from "./use-resource";

export function TrainJourney({
  trainCode,
  trainDate,
  from,
  to,
}: {
  trainCode: string;
  trainDate: string | null;
  from?: string;
  to?: string;
}) {
  const api = useApi();
  const load = useCallback(
    (signal: AbortSignal) => api.trainJourney(trainCode, trainDate, signal),
    [api, trainCode, trainDate],
  );
  // the collector reads each train's stops once a minute
  const journey = useResource(load, { interval: 60_000 });
  const stops = journey.data?.stops ?? [];
  const list = journeyCalls(stops);
  const current = list.calls[list.position];
  const stale = !!journey.error || !!journey.data?.stale;

  return (
    <View style={{ gap: 12 }}>
      {journey.error ? (
        <Notice
          title={
            journey.data ? "Showing the last known stops" : "Stops unavailable"
          }
          darken
          retry={journey.refresh}
        >
          {journey.error}
        </Notice>
      ) : null}
      {journey.data?.stale && !journey.error ? (
        <Notice title="Stop times may be out of date" retry={journey.refresh}>
          The Irish Rail train movement feed has stopped updating.
        </Notice>
      ) : null}
      {journey.kind === "loading" ? <Skeleton label="Loading stops" /> : null}
      {journey.data && !stops.length ? (
        <Notice title="No stops yet" retry={journey.refresh}>
          A train’s stops appear here shortly before it sets off.
        </Notice>
      ) : null}
      {stops.length ? (
        <>
          <Copy variant="section" accessibilityRole="header">
            {stops[0].trainOrigin && stops[0].trainDestination
              ? `${stops[0].trainOrigin} to ${stops[0].trainDestination}`
              : "Stops"}
          </Copy>
          {!from && !stale && current ? (
            <Copy variant="label" tone="brand">
              {[
                list.marker,
                current.name,
                current.time ?? current.scheduled,
                current.delay !== null && spokenDelay(current.delay),
              ]
                .filter(Boolean)
                .join(" · ")}
            </Copy>
          ) : null}
          <StopList {...list} from={from} to={to} stale={stale} />
        </>
      ) : null}
    </View>
  );
}
