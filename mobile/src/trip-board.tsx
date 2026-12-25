import { useCallback, useState, type ReactNode } from "react";
import { Share, View } from "react-native";

import { dublinTime, type TripBus, type TripTrain } from "./api";
import { arrivalText, assessment, deadlineFor } from "./arrive-by";
import { ArriveByField } from "./arrive-by-field";
import { BusJourney } from "./bus-journey";
import { BusAttribution, BusRoute } from "./bus-stops";
import {
  busArrival,
  busDeparture,
  busExpectedArrival,
  busStatus,
  operatorInfo,
  orderBuses,
  positionNote,
} from "./bus-trip";
import type { DelayStatus } from "./delay";
import type { Trip } from "./saved-trips";
import { useApi } from "./session";
import { spokenStatus } from "./stop-list";
import { TrainJourney } from "./train-journey";
import { TripAlerts } from "./trip-alerts";
import {
  countdown,
  dayLabel,
  departure,
  heustonNotice,
  nextDayNotice,
  orderTrains,
  shareText,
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

function Stops({
  service,
  from,
  to,
  onBack,
}: {
  service: TripTrain | TripBus;
  from: string;
  to: string;
  onBack: () => void;
}) {
  const bus = "tripId" in service;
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
          {bus
            ? [
                service.routeShortName || "Bus",
                service.headsign || service.destination,
              ]
                .filter(Boolean)
                .join(" ")
            : `Train ${service.trainCode}`}
        </Copy>
        <Button label="Back to trip" onPress={onBack} />
      </View>
      {bus ? (
        <BusJourney bus={service} from={from} to={to} />
      ) : (
        <TrainJourney
          cancelled={service.state === "CANCELLED"}
          trainCode={service.trainCode}
          trainDate={service.trainDate}
          from={from}
          to={to}
        />
      )}
    </Screen>
  );
}

function DepartureTime({
  time,
  headline,
  cancelled,
  label,
  tone,
}: DelayStatus & {
  time: string;
  headline: boolean;
  cancelled: boolean;
}) {
  return (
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
  );
}

function TrainRow({
  train,
  to,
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
  to: string;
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
  const result = assessment(train, deadline, stale, now, headline);
  const verdict = result?.label;
  const count = headline ? result?.count : null;
  const marker = lastLikely ? "Last train marked ‘Very likely in time’" : null;
  const details = [
    `Train ${train.trainCode}`,
    Date.parse(scheduled) !== Date.parse(leaving) &&
      `Scheduled ${tripTime(scheduled, now)}`,
  ]
    .filter(Boolean)
    .join(" · ");
  const report = train.lastLocation
    ? [
        train.lastSeenAt && tripTime(train.lastSeenAt, now),
        heustonNotice(train, to, now) ?? train.lastLocation,
      ]
        .filter(Boolean)
        .join(" · ")
    : null;
  const record =
    !train.usual && verdict ? null : usualRecord(train.usual, later);
  const accessible = [
    day,
    `Departure ${time}`,
    spokenStatus(label, train.departureDelayMinutes),
    details,
    arrival,
    verdict,
    count,
    result?.note,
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
        <DepartureTime
          time={time}
          headline={headline}
          cancelled={cancelled}
          label={label}
          tone={tone}
        />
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
        {result?.note ? (
          <Copy variant="small" tone="secondary">
            {result.note}
          </Copy>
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

function BusRow({
  bus,
  first,
  headline,
  now,
  stale,
  onPress,
}: {
  bus: TripBus;
  first: boolean;
  headline: boolean;
  now: number;
  stale: boolean;
  onPress: () => void;
}) {
  const route = bus.routeShortName || "Bus";
  const destination = bus.headsign || bus.destination;
  const leaving = busDeparture(bus, now);
  const time = tripTime(leaving, now);
  const { label, tone } = busStatus(bus, now, stale);
  const arrival = busArrival(bus, now, stale);
  const position = positionNote(bus, now);
  const details = [
    leaving !== bus.scheduledDeparture &&
      `Scheduled ${tripTime(bus.scheduledDeparture, now)}`,
    bus.lastSeenAt && `Last report ${tripTime(bus.lastSeenAt, now)}`,
    bus.state === "SCHEDULED" && operatorInfo(bus),
  ]
    .filter(Boolean)
    .join(" · ");
  const accessible = [
    route,
    destination,
    `Departure ${time}`,
    spokenStatus(label, bus.departureDelayMinutes),
    arrival,
    position,
    details,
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
        <View style={{ flexDirection: "row", alignItems: "center", gap: 10 }}>
          <BusRoute route={route} />
          {destination ? (
            <Copy variant={headline ? "section" : "label"} style={{ flex: 1 }}>
              {destination}
            </Copy>
          ) : null}
        </View>
        <DepartureTime
          time={time}
          headline={headline}
          cancelled={bus.state === "CANCELLED"}
          label={label}
          tone={tone}
        />
        {arrival ? <Copy variant="label">{arrival}</Copy> : null}
        {position ? (
          <Copy variant="small" tone="secondary">
            {position}
          </Copy>
        ) : null}
        {details ? (
          <Copy variant="small" tone="secondary">
            {details}
          </Copy>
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
  saved,
  children,
}: {
  trip: Trip;
  saved: boolean;
  direction: ReactNode;
  onTime: (value?: string) => void;
  saving: boolean;
  children: ReactNode;
}) {
  const [selected, setSelected] = useState<TripTrain | TripBus>();
  const api = useApi();
  const bus = trip.mode === "bus";
  const from = bus ? trip.from.stopId : trip.from.stationCode;
  const to = bus ? trip.to.stopId : trip.to.stationCode;
  const now = useNow();
  const deadline = bus ? null : deadlineFor(trip.arriveBy, now);
  const load = useCallback(
    async (signal: AbortSignal) =>
      bus
        ? api.busTrip(from, to, signal)
        : api.railTrip(from, to, deadline, signal),
    [api, bus, from, to, deadline],
  );
  const board = useResource(load, {
    enabled: !selected,
    interval: bus ? 60_000 : 45_000,
  });
  const data = board.data;
  if (selected)
    return (
      <Stops
        service={selected}
        from={from}
        to={to}
        onBack={() => setSelected(undefined)}
      />
    );

  const buses =
    data && "buses" in data ? orderBuses(data.buses, now) : undefined;
  const rail = data && "trains" in data ? data : undefined;
  const { headline, later, earlier, next, noMoreToday } = orderTrains(
    rail?.trains ?? [],
    now,
  );

  const stale = !!board.error || !!data?.liveStale;
  const lastLikely = later.findLast(
    (train) =>
      assessment(train, deadline, stale, now)?.label === "Very likely in time",
  );
  const finished = rail?.hasTimetable && noMoreToday;
  const cancelled = !next || headline.length > 1;
  const leaving = buses?.next
    ? busDeparture(buses.next, now)
    : next && departure(next);
  const soon = leaving && !stale ? countdown(leaving, now) : "";
  const title = finished
    ? ((next && nextDayNotice(departure(next), now)) ?? "No more trains today")
    : deadline
      ? "Next departure"
      : "Next train";

  const upNext = bus ? buses?.next : next;
  const share =
    upNext && data && !stale ? (
      <Button
        label="Share arrival time"
        onPress={() =>
          void Share.share({
            message: shareText(
              upNext,
              "tripId" in upNext
                ? busExpectedArrival(upNext, now)
                : upNext.expectedArrival,
              bus ? "bus" : "train",
              data.to.name,
              now,
            ),
          }).catch(() => undefined)
        }
      />
    ) : null;

  const alerts = saved ? (
    <TripAlerts
      key={`${from}:${to}`}
      trip={trip}
      departure={(buses?.next ?? next)?.scheduledDeparture}
    />
  ) : null;

  function group(title: string, rows: TripTrain[] | TripBus[]) {
    if (!rows.length) return null;
    return (
      <View style={{ gap: 8 }}>
        <Copy variant="section" accessibilityRole="header">
          {soon && (rows === headline || rows === buses?.headline)
            ? `${title} · ${soon}`
            : title}
        </Copy>
        <Card>
          {rows.map((row, index) =>
            "tripId" in row ? (
              <BusRow
                key={`${row.tripId}:${row.serviceDate}`}
                bus={row}
                first={index === 0}
                headline={row === buses?.next}
                now={now}
                stale={stale}
                onPress={() => setSelected(row)}
              />
            ) : (
              <TrainRow
                key={`${row.trainCode}:${row.trainDate}`}
                train={row}
                to={to}
                headline={row === next}
                later={rows === later}
                stale={stale}
                deadline={rows === earlier ? null : deadline}
                lastLikely={row === lastLikely}
                now={now}
                first={index === 0}
                onPress={() => setSelected(row)}
              />
            ),
          )}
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
        {!bus ? (
          <ArriveByField
            key={from}
            time={trip.arriveBy}
            deadline={deadline}
            now={now}
            saving={saving}
            onTime={onTime}
          />
        ) : null}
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
      {board.kind === "loading" ? (
        <Skeleton label={bus ? "Loading buses" : "Loading trains"} />
      ) : null}
      {data?.liveStale ? (
        <Notice title="Live times may be out of date">
          {data.liveUpdatedAt
            ? `Last update: ${tripTime(data.liveUpdatedAt, now)}.`
            : "No live update received yet."}
        </Notice>
      ) : null}
      {bus ? (
        <>
          {buses && !buses.headline.length ? (
            data?.hasTimetable ? (
              <Notice title="No direct buses found">
                No direct services found between these stops.
              </Notice>
            ) : (
              <Notice title="No live buses found on this trip right now">
                This list only covers buses the NTA is reporting.
              </Notice>
            )
          ) : null}
          {buses &&
            group(
              !buses.next
                ? "Cancelled buses"
                : buses.headline.length > 1
                  ? "Cancelled service and next bus"
                  : "Next bus",
              buses.headline,
            )}
          {share}
          {children}
          {alerts}
          {buses && group("Later buses", buses.later)}
          <BusAttribution />
        </>
      ) : (
        <>
          {rail && !rail.hasTimetable ? (
            <Notice title="Timetable unavailable">
              {rail.trains.length
                ? "Only trains with live reports are shown."
                : "No live trains reported for this trip."}
            </Notice>
          ) : null}
          {rail?.hasTimetable && !rail.trains.length ? (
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
          {share}
          {children}
          {alerts}
          {group("Later trains", later)}
          {group("Earlier trains", earlier)}
          <Copy variant="small" tone="secondary">
            Timetable: National Transport Authority, CC BY 4.0
          </Copy>
        </>
      )}
    </Screen>
  );
}
