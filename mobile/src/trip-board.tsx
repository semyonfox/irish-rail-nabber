import { useCallback, useState, type ReactNode } from "react";
import { View } from "react-native";

import { dublinTime, type TripTrain } from "./api";
import { arrivalText, assessment, deadlineFor } from "./arrive-by";
import { ArriveByField } from "./arrive-by-field";
import type { Trip } from "./saved-trips";
import { useApi } from "./session";
import { TrainJourney } from "./train-journey";
import {
  dayLabel,
  departure,
  orderTrains,
  tripStatus,
  tripTime,
  usualRecord,
} from "./trip";
import {
  Button,
  Card,
  Copy,
  Figures,
  Notice,
  Row,
  Screen,
  Skeleton,
  useBack,
  useNow,
} from "./ui";
import { useResource } from "./use-resource";

function Stops({ train, onBack }: { train: TripTrain; onBack: () => void }) {
  useBack(onBack);
  return (
    <Screen title="My trip">
      <View
        style={{
          flexDirection: "row",
          flexWrap: "wrap",
          alignItems: "center",
          gap: 12,
        }}
      >
        <Copy variant="section" accessibilityRole="header">
          Train {train.trainCode}
        </Copy>
        <Button label="Back to trip" onPress={onBack} />
      </View>
      <TrainJourney trainCode={train.trainCode} trainDate={train.trainDate} />
    </Screen>
  );
}

function TrainRow({
  train,
  now,
  stale,
  headline,
  deadline,
  lastLikely,
  later,
  first,
  onPress,
}: {
  train: TripTrain;
  now: number;
  stale: boolean;
  headline: boolean;
  deadline: string | null;
  lastLikely: boolean;
  later: boolean;
  first: boolean;
  onPress: () => void;
}) {
  const { label, tone } = tripStatus(train, stale, now);
  const leaving = departure(train);
  const day = dayLabel(leaving, now);
  const time = dublinTime.format(Date.parse(leaving));
  const scheduled = train.scheduledDeparture;
  const cancelled = train.state === "CANCELLED";
  const arrival = arrivalText(
    train,
    now,
    day,
    stale ? "stale" : headline ? "range" : "estimate",
  );
  const result = assessment(train, deadline, stale);
  const verdict =
    result?.label ??
    (deadline && headline && !stale ? "Not enough runs to judge" : null);
  const count = headline ? result?.count : null;
  const marker = lastLikely ? "Last train shown with this chance" : null;
  const details = [
    `Train ${train.trainCode}`,
    Date.parse(scheduled) !== Date.parse(leaving) &&
      `Scheduled ${tripTime(scheduled, now)}`,
  ]
    .filter(Boolean)
    .join(" · ");
  const report = train.lastLocation
    ? [train.lastSeenAt && tripTime(train.lastSeenAt, now), train.lastLocation]
        .filter(Boolean)
        .join(" · ")
    : null;
  const record =
    !train.usual && verdict ? null : usualRecord(train.usual, later);
  const accessible = [
    day,
    `Departure ${time}`,
    label,
    details,
    arrival,
    verdict,
    count,
    marker,
    report && `Last report: ${report}`,
    record,
    "Show stops",
  ]
    .filter(Boolean)
    .join(", ");
  return (
    <Row first={first} label={accessible} onPress={onPress}>
      <View
        style={{
          flex: 1,
          gap: headline ? 8 : 4,
          paddingVertical: headline ? 6 : 2,
        }}
      >
        {day ? (
          <Copy variant="label" tone="brand">
            {day}
          </Copy>
        ) : null}
        <View
          style={{
            flexDirection: "row",
            flexWrap: "wrap",
            alignItems: "center",
            columnGap: 12,
            rowGap: 4,
          }}
        >
          <Figures
            style={[
              headline
                ? { fontSize: 36, lineHeight: 43 }
                : { fontSize: 22, lineHeight: 28 },
              cancelled && { textDecorationLine: "line-through" },
            ]}
          >
            {time}
          </Figures>
          <Copy variant={headline ? "section" : "label"} tone={tone}>
            {label}
          </Copy>
        </View>
        <View style={{ gap: 2 }}>
          <Copy variant="small" tone="secondary">
            {details}
          </Copy>
          {arrival ? <Copy variant="label">{arrival}</Copy> : null}
        </View>
        {verdict ? (
          <View style={{ gap: 2 }}>
            <Copy
              variant={headline ? "section" : "label"}
              tone={lastLikely ? "brand" : "ink"}
            >
              {verdict}
            </Copy>
            {count ? <Copy variant="small">{count}</Copy> : null}
            {marker ? (
              <Copy variant="small" tone="brand">
                {marker}
              </Copy>
            ) : null}
          </View>
        ) : null}
        {report || record ? (
          <View style={{ gap: 2 }}>
            {report ? (
              <Copy variant="small" tone="secondary">
                {report}
              </Copy>
            ) : null}
            {record ? (
              <Copy variant="small" tone="secondary">
                {record}
              </Copy>
            ) : null}
          </View>
        ) : null}
      </View>
    </Row>
  );
}

export function TripBoard({
  trip,
  direction,
  onTime,
  saving,
  children,
}: {
  trip: Trip;
  direction: ReactNode;
  onTime: (value?: string) => void;
  saving: boolean;
  children: ReactNode;
}) {
  const [selected, setSelected] = useState<TripTrain>();
  const api = useApi();
  const from = trip.from.stationCode;
  const to = trip.to.stationCode;
  const now = useNow();
  const deadline = deadlineFor(trip.arriveBy, now);
  const load = useCallback(
    (signal: AbortSignal) => api.railTrip(from, to, deadline, signal),
    [api, from, to, deadline],
  );
  const board = useResource(load, { interval: 45_000 });
  const data = board.data;
  if (selected)
    return <Stops train={selected} onBack={() => setSelected(undefined)} />;

  const { headline, later, earlier, next, noMoreToday } = orderTrains(
    data?.trains ?? [],
    now,
  );

  const stale = !!board.error || !!data?.liveStale;
  const lastLikely = later.findLast(
    (train) =>
      assessment(train, deadline, stale)?.label === "Very likely in time",
  );
  const finished = data?.hasTimetable && noMoreToday;
  const cancelled = !next || headline.length > 1;
  const title = finished
    ? "No more trains today"
    : deadline
      ? "Next departure"
      : "Next train";

  function group(title: string, trains: TripTrain[]) {
    if (!trains.length) return null;
    return (
      <View style={{ gap: 8 }}>
        <Copy variant="section" accessibilityRole="header">
          {title}
        </Copy>
        <Card>
          {trains.map((train, index) => (
            <TrainRow
              key={`${train.trainCode}:${train.trainDate}`}
              train={train}
              headline={train === next}
              later={trains === later}
              stale={stale}
              deadline={trains === earlier ? null : deadline}
              lastLikely={train === lastLikely}
              now={now}
              first={index === 0}
              onPress={() => setSelected(train)}
            />
          ))}
        </Card>
      </View>
    );
  }

  return (
    <Screen
      title="My trip"
      refresh={board.refresh}
      refreshing={board.refreshing}
    >
      <View style={{ gap: 10 }}>
        {direction}
        <ArriveByField
          key={from}
          time={trip.arriveBy}
          deadline={deadline}
          now={now}
          saving={saving}
          onTime={onTime}
        />
      </View>
      {board.error ? (
        <Notice
          title={
            data ? "Showing the last trip times" : "Trip times unavailable"
          }
          darken
          retry={board.refresh}
        >
          {board.error}
        </Notice>
      ) : null}
      {board.kind === "loading" ? <Skeleton label="Loading trains" /> : null}
      {data?.liveStale ? (
        <Notice title="Live times may be out of date">
          {data.liveUpdatedAt
            ? `Last update: ${tripTime(data.liveUpdatedAt, now)}.`
            : "No live update received yet."}
        </Notice>
      ) : null}
      {data && !data.hasTimetable ? (
        <Notice title="Timetable unavailable">
          {data.trains.length
            ? "Only trains with live reports are shown."
            : "No live trains reported for this trip."}
        </Notice>
      ) : null}
      {data?.hasTimetable && !data.trains.length ? (
        <Notice title="No direct trains">
          No direct services found between these stations.
        </Notice>
      ) : null}
      {finished && cancelled ? <Copy variant="label">{title}</Copy> : null}
      {group(
        !next
          ? "Cancelled trains"
          : cancelled
            ? "Cancelled service and next train"
            : title,
        headline,
      )}
      {children}
      {group("Later trains", later)}
      {group("Earlier trains", earlier)}
      <Copy variant="small" tone="secondary">
        Timetable: National Transport Authority, CC BY 4.0
      </Copy>
    </Screen>
  );
}
