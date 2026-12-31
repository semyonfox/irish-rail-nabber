import { useCallback, useMemo } from "react";
import { View } from "react-native";

import { dublinTime } from "./api";
import { journeyCalls } from "./journey";
import { useApi } from "./session";
import { StopList } from "./stop-list";
import { fonts } from "./theme";
import { stationStatus, trainStatus } from "./train-status";
import { Copy, Notice, Skeleton, useNow } from "./ui";
import { useResource } from "./use-resource";

export type Train = {
  trainCode: string;
  trainDate: string | null;
  cancelled?: boolean;
};

export function useTrainJourney(train: Train | undefined, from?: string) {
  const api = useApi();
  const code = train?.trainCode ?? "";
  const date = train?.trainDate ?? null;
  const cancelled = train?.cancelled ?? false;
  const load = useCallback(
    (signal: AbortSignal) => api.trainJourney(code, date, signal),
    [api, code, date],
  );
  // the collector reads each train's stops once a minute
  const journey = useResource(load, { enabled: !!code, interval: 60_000 });
  const stops = journey.data?.stops;
  const list = useMemo(
    () => journeyCalls(stops ?? [], from, cancelled),
    [stops, from, cancelled],
  );
  return {
    ...journey,
    stops: stops ?? [],
    list,
    cancelled,
    stale: !!journey.error || !!journey.data?.stale,
  };
}

type Journey = ReturnType<typeof useTrainJourney>;

export function TrainSummary({
  journey,
  station,
}: {
  journey: Journey;
  station?: string;
}) {
  const clock = dublinTime.format(useNow());
  const { list, stops, cancelled, stale } = journey;
  if (!cancelled && !stops.length) return null;
  const { headline, tone, detail } = trainStatus(list, {
    clock,
    cancelled,
    stale,
  });
  const here = list.calls[list.position];
  const asked =
    station && station !== here?.id && !cancelled && !stale
      ? stationStatus(list.calls, station)
      : null;
  return (
    <View style={{ gap: 4 }}>
      <Copy
        tone={tone}
        accessibilityLiveRegion="polite"
        style={{ fontFamily: fonts.strong, fontSize: 30, lineHeight: 36 }}
      >
        {headline}
      </Copy>
      {detail ? <Copy tone="secondary">{detail}</Copy> : null}
      {asked ? <Copy>{asked}</Copy> : null}
    </View>
  );
}

export function JourneyNotices({ journey }: { journey: Journey }) {
  const { data, error, stops, cancelled, refresh } = journey;
  return (
    <>
      {error ? (
        <Notice
          title={data ? "Showing the last known stops" : "Stops unavailable"}
          darken
          retry={refresh}
        >
          {error}
        </Notice>
      ) : null}
      {data?.stale && !error ? (
        <Notice title="Stop times may be out of date" retry={refresh}>
          The Irish Rail train movement feed has stopped updating.
        </Notice>
      ) : null}
      {journey.kind === "loading" ? <Skeleton label="Loading stops" /> : null}
      {data && !stops.length ? (
        <Notice
          title={cancelled ? "No stops available" : "No delay reported yet"}
          retry={refresh}
        >
          {cancelled
            ? undefined
            : "A train’s stops and delay appear here shortly before it sets off."}
        </Notice>
      ) : null}
    </>
  );
}

export function TrainJourney({
  trainCode,
  trainDate,
  cancelled = false,
  from,
  to,
}: Train & { from?: string; to?: string }) {
  const journey = useTrainJourney({ trainCode, trainDate, cancelled }, from);
  const { stops, list, stale } = journey;

  return (
    <View style={{ gap: 12 }}>
      {stops.length ? (
        <Copy variant="section" accessibilityRole="header">
          {stops[0].trainOrigin && stops[0].trainDestination
            ? `${stops[0].trainOrigin} to ${stops[0].trainDestination}`
            : "Stops"}
        </Copy>
      ) : null}
      {/* My trip already says how late the train is where you get on */}
      {!from || cancelled ? <TrainSummary journey={journey} /> : null}
      <JourneyNotices journey={journey} />
      {stops.length ? (
        <StopList {...list} from={from} to={to} stale={stale} />
      ) : null}
    </View>
  );
}
