import { useCallback } from "react";
import { View } from "react-native";

import { journeyCalls } from "./journey";
import { useApi } from "./session";
import { Card, Copy, Delay, Figures, Notice, Row, Skeleton } from "./ui";
import { useResource } from "./use-resource";

export function TrainJourney({
  trainCode,
  trainDate,
}: {
  trainCode: string;
  trainDate: string | null;
}) {
  const api = useApi();
  const load = useCallback(
    (signal: AbortSignal) => api.trainJourney(trainCode, trainDate, signal),
    [api, trainCode, trainDate],
  );
  // the collector reads each train's stops once a minute
  const journey = useResource(load, { interval: 60_000 });
  const stops = journey.data?.stops ?? [];
  const { calls, next } = journeyCalls(stops);
  const arrived = next >= calls.length;
  const current = calls[arrived ? calls.length - 1 : next];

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
      {journey.data && !current ? (
        <Notice title="No stops yet" retry={journey.refresh}>
          A train’s stops appear here shortly before it sets off.
        </Notice>
      ) : null}
      {current ? (
        <>
          <Copy variant="section" accessibilityRole="header">
            {stops[0].trainOrigin && stops[0].trainDestination
              ? `${stops[0].trainOrigin} to ${stops[0].trainDestination}`
              : "Stops"}
          </Copy>
          <Card>
            <Row first>
              <View style={{ flex: 1 }}>
                <Copy variant="small" tone="secondary">
                  {arrived
                    ? "Arrived"
                    : next === 0
                      ? "Leaves from"
                      : "Next stop"}
                </Copy>
                <Copy variant="label">{current.name}</Copy>
              </View>
              <Figures>{current.time ?? "–"}</Figures>
              <Delay minutes={current.delay} />
            </Row>
          </Card>
          <Card>
            {calls.map((call, index) => {
              const tone = index < next ? "muted" : "ink";
              return (
                <Row key={call.order} first={index === 0}>
                  <Figures tone={tone} style={{ minWidth: 48 }}>
                    {call.time ?? "–"}
                  </Figures>
                  <Copy
                    variant={index === next ? "label" : "body"}
                    tone={tone}
                    style={{ flex: 1 }}
                  >
                    {call.name}
                  </Copy>
                  <Delay minutes={call.delay} />
                </Row>
              );
            })}
          </Card>
        </>
      ) : null}
    </View>
  );
}
