import { memo, useCallback, useEffect, useMemo, useState } from "react";
import { Linking, View } from "react-native";

import {
  clock,
  dublinTime,
  updatedLine,
  type BusDeparture,
  type BusStop,
} from "../src/api";
import type { MapPoint } from "../src/map-data";
import { MapPanel } from "../src/map-panel";
import { useApi } from "../src/session";
import { usePalette } from "../src/theme";
import {
  Button,
  Copy,
  Delay,
  failureTitle,
  Field,
  Figures,
  frameStyle,
  Notice,
  PagedList,
  Row,
  Screen,
  Skeleton,
  uniqueKeys,
  useBack,
  dueText,
  useNow,
} from "../src/ui";
import { useResource } from "../src/use-resource";

const stopName = (stop: BusStop) =>
  stop.stopName || stop.stopCode || stop.stopId;
const stopKey = (stop: BusStop) => stop.stopId;
const keyedRowKey = <T,>(row: { key: string; item: T }) => row.key;
const cancelledPattern = /cancel|skip|delet/i;
// gtfs can send a realtime time without a delay, so derive it when it's missing
function busDelay(bus: {
  delaySeconds: number | null;
  expectedTime: string | null;
  scheduledTime: string | null;
}) {
  if (bus.delaySeconds != null) return Math.round(bus.delaySeconds / 60);
  if (!bus.expectedTime || !bus.scheduledTime) return null;
  if (bus.expectedTime === bus.scheduledTime) return null;
  const minutes = Math.round(
    (Date.parse(bus.expectedTime) - Date.parse(bus.scheduledTime)) / 60_000,
  );
  return Number.isFinite(minutes) ? minutes : null;
}

const routeName = (shortName: string | null, routeId: string | null) =>
  shortName || routeId || "Bus";

function Attribution() {
  return (
    <View style={{ flexDirection: "row", flexWrap: "wrap", columnGap: 8 }}>
      <Button
        label="NTA bus data"
        onPress={() =>
          void Linking.openURL("https://data.gov.ie/dataset/nta-gtfs")
        }
      />
      <Button
        label="CC BY 4.0"
        onPress={() =>
          void Linking.openURL("https://creativecommons.org/licenses/by/4.0/")
        }
      />
    </View>
  );
}

function LiveBuses({ onStops }: { onStops: () => void }) {
  const { busPositions } = useApi();
  const live = useResource(busPositions, { interval: 60_000 });
  const lastSuccess = live.data?.lastSuccess;
  // ADR-0004
  const age =
    lastSuccess && live.data
      ? live.data.receivedAt - Date.parse(lastSuccess)
      : NaN;
  const current = Number.isFinite(age) && age > -60_000 && age < 240_000;
  const points = useMemo(
    () =>
      (live.data?.vehicles ?? []).flatMap<MapPoint>((vehicle, index) => {
        if (vehicle.latitude === 0 && vehicle.longitude === 0) return [];
        return [
          {
            id:
              vehicle.entityId ||
              [vehicle.vehicleId, vehicle.routeId, index].join(":"),
            latitude: vehicle.latitude,
            longitude: vehicle.longitude,
            label: routeName(vehicle.routeShortName, vehicle.routeId),
            detail: [vehicle.headsign, vehicle.operatorName]
              .filter(Boolean)
              .join(" · "),
          },
        ];
      }),
    [live.data?.vehicles],
  );

  return (
    <Screen title="Buses" refresh={live.refresh} refreshing={live.refreshing}>
      <View
        style={{
          flexDirection: "row",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 12,
        }}
      >
        <Copy variant="section" accessibilityRole="header" style={{ flex: 1 }}>
          Vehicle positions
        </Copy>
        <Button label="Find a stop" onPress={onStops} />
      </View>
      <MapPanel
        points={points}
        mode="bus"
        caption={
          lastSuccess
            ? `${current ? "Updated" : "Last update"} ${clock(lastSuccess) ?? "unknown"}`
            : null
        }
        loading={live.kind === "loading"}
        error={live.error ? updatedLine(live.error, live.updatedAt) : undefined}
        offline={live.offline}
        empty={
          current
            ? "No bus positions reported."
            : "Realtime bus positions unavailable."
        }
        retry={live.refresh}
      />
      {live.data && !live.error && !current ? (
        <Notice title="Waiting for the NTA feed" retry={live.refresh}>
          {points.length > 0
            ? "These positions may be out of date. You can still look up a stop."
            : "You can still look up a stop."}
        </Notice>
      ) : null}
      <Attribution />
    </Screen>
  );
}

const StopRow = memo(function StopRow({
  stop,
  first,
  last,
  onSelect,
}: {
  stop: BusStop;
  first: boolean;
  last: boolean;
  onSelect: (stop: BusStop) => void;
}) {
  const colours = usePalette();
  const name = stopName(stop);
  const handlePress = useCallback(() => onSelect(stop), [onSelect, stop]);
  return (
    <View style={frameStyle(first, last, colours)}>
      <Row
        first={first}
        label={stop.stopCode ? `${name}, stop ${stop.stopCode}` : name}
        onPress={handlePress}
      >
        <Copy variant="label" style={{ flex: 1 }}>
          {name}
        </Copy>
        {stop.stopCode ? (
          <Figures variant="small" tone="secondary">
            {stop.stopCode}
          </Figures>
        ) : null}
      </Row>
    </View>
  );
});

type PreparedDeparture = {
  bus: BusDeparture;
  time: string | null;
  at: number;
  route: string;
  cancelled: boolean;
  minutes: number | null;
  scheduled: boolean;
};

function prepareDeparture(bus: BusDeparture): PreparedDeparture {
  const minutes = busDelay(bus);
  return {
    bus,
    time: clock(bus.expectedTime) ?? clock(bus.scheduledTime),
    at: Date.parse(bus.expectedTime ?? bus.scheduledTime ?? ""),
    route: routeName(bus.routeShortName, bus.routeId),
    cancelled: cancelledPattern.test(bus.scheduleRelationship ?? ""),
    minutes,
    // ADR-0004
    scheduled:
      minutes == null &&
      bus.scheduledTime != null &&
      (bus.expectedTime == null || bus.expectedTime === bus.scheduledTime),
  };
}

const DepartureRow = memo(function DepartureRow({
  entry,
  due,
  first,
  last,
}: {
  entry: PreparedDeparture;
  due: string | null;
  first: boolean;
  last: boolean;
}) {
  const colours = usePalette();
  const { bus, time, route, cancelled, minutes, scheduled } = entry;
  return (
    <View style={frameStyle(first, last, colours)}>
      <Row first={first}>
        <View
          style={{ width: 80, alignItems: "flex-end" }}
          accessible
          accessibilityLabel={[time, due].filter(Boolean).join(", ")}
        >
          <Figures>{time ?? "–"}</Figures>
          {due ? (
            <Figures variant="small" tone="secondary">
              {due}
            </Figures>
          ) : null}
        </View>
        <View style={{ flex: 1, gap: 3 }}>
          <View
            style={{
              alignSelf: "flex-start",
              backgroundColor: colours.busSoft,
              borderRadius: 4,
              paddingHorizontal: 6,
            }}
          >
            <Figures variant="small" tone="busDeep">
              {route}
            </Figures>
          </View>
          <Copy variant="label">
            {bus.headsign || bus.routeLongName || "Destination unavailable"}
          </Copy>
          {bus.operatorName ? (
            <Copy variant="small" tone="secondary">
              {bus.operatorName}
            </Copy>
          ) : null}
        </View>
        <Delay minutes={minutes} cancelled={cancelled} scheduled={scheduled} />
      </Row>
    </View>
  );
});

function latestFetch(rows: readonly { fetchedAt: string }[]) {
  let latest = Number.NEGATIVE_INFINITY;
  for (const row of rows) {
    const at = Date.parse(row.fetchedAt);
    if (at > latest) latest = at;
  }
  return Number.isFinite(latest) ? latest : null;
}

function departureStatus(at: number | null, now: number) {
  if (at == null || !Number.isFinite(at)) return null;
  const time = dublinTime.format(at);
  if (!time) return null;
  const age = now - at;
  const current = age > -60_000 && age < 240_000;
  return { current, label: `${current ? "Updated" : "Last update"} ${time}` };
}

function StopSearch({
  search,
  setSearch,
  onMap,
  onSelect,
}: {
  search: string;
  setSearch: (search: string) => void;
  onMap: () => void;
  onSelect: (stop: BusStop) => void;
}) {
  useBack(onMap);
  const needle = search.trim();
  const [settled, setSettled] = useState(needle);
  const api = useApi();
  const load = useCallback(
    (signal: AbortSignal): Promise<BusStop[]> => {
      if (settled.length < 2) {
        const none: BusStop[] = [];
        return Promise.resolve(none);
      }
      return api.busStops(settled, signal);
    },
    [api, settled],
  );
  const stops = useResource(load, { maxAge: 300_000 });
  const showResults = needle.length >= 2 && settled === needle;
  const rows = useMemo(
    () => (showResults ? (stops.data ?? []) : []),
    [showResults, stops.data],
  );

  useEffect(() => {
    const delay = needle.length < 2 ? 0 : 450;
    const timer = setTimeout(() => setSettled(needle), delay);
    return () => clearTimeout(timer);
  }, [needle]);

  const renderStop = useCallback(
    (stop: BusStop, index: number) => (
      <StopRow
        stop={stop}
        first={index === 0}
        last={index === rows.length - 1}
        onSelect={onSelect}
      />
    ),
    [onSelect, rows.length],
  );

  return (
    <PagedList
      title="Buses"
      refresh={showResults ? stops.refresh : undefined}
      refreshing={stops.refreshing}
      data={rows}
      keyExtractor={stopKey}
      footer={<Attribution />}
      header={
        <>
          <View style={{ alignItems: "flex-start" }}>
            <Button label="Back to map" onPress={onMap} />
          </View>
          <Field
            label="Find a stop"
            placeholder="Stop name or number"
            value={search}
            onChangeText={setSearch}
            // the api rejects searches over 100 characters
            maxLength={100}
            returnKeyType="search"
          />
          {needle.length < 2 ? (
            <Copy variant="small" tone="secondary">
              Enter at least two characters.
            </Copy>
          ) : null}
          {needle.length >= 2 && !showResults ? (
            <Skeleton label="Finding stops" />
          ) : null}
          {showResults && stops.error ? (
            <Notice
              title={failureTitle(
                stops.offline,
                rows.length > 0,
                "Showing the last stops",
                "Stop search unavailable",
              )}
              darken
              retry={stops.refresh}
            >
              {updatedLine(stops.error, stops.updatedAt)}
            </Notice>
          ) : null}
          {showResults && stops.kind === "loading" ? (
            <Skeleton label="Finding stops" />
          ) : null}
          {showResults && stops.data?.length === 0 ? (
            <Notice title="No matching stops">
              Try a different stop name or number.
            </Notice>
          ) : null}
        </>
      }
      renderItem={renderStop}
    />
  );
}

function BusBoard({ stop, onBack }: { stop: BusStop; onBack: () => void }) {
  useBack(onBack);
  const api = useApi();
  const load = useCallback(
    (signal: AbortSignal) => api.busBoard(stop.stopId, signal),
    [api, stop.stopId],
  );
  const board = useResource(load, { interval: 60_000 });
  const now = useNow();
  const rows = useMemo(() => board.data ?? [], [board.data]);
  const prepared = useMemo(() => rows.map(prepareDeparture), [rows]);
  const keyed = useMemo(
    () =>
      uniqueKeys(
        prepared,
        ({ bus }) =>
          `${bus.entityId ?? bus.tripId ?? "trip"}:${bus.serviceDate ?? ""}:${bus.scheduledTime ?? bus.expectedTime ?? ""}`,
      ),
    [prepared],
  );
  const fetchedAt = useMemo(() => latestFetch(rows), [rows]);
  const status = departureStatus(fetchedAt, now);
  const renderDeparture = useCallback(
    (row: (typeof keyed)[number], index: number) => {
      const due = Number.isFinite(row.item.at)
        ? dueText(Math.round((row.item.at - now) / 60_000))
        : null;
      return (
        <DepartureRow
          entry={row.item}
          due={due}
          first={index === 0}
          last={index === keyed.length - 1}
        />
      );
    },
    [keyed.length, now],
  );

  return (
    <PagedList
      title="Buses"
      refresh={board.refresh}
      refreshing={board.refreshing}
      data={keyed}
      extraData={now}
      keyExtractor={keyedRowKey}
      footer={<Attribution />}
      header={
        <>
          <View style={{ flexDirection: "row", alignItems: "center", gap: 12 }}>
            <View style={{ flex: 1 }}>
              <Copy variant="section" accessibilityRole="header">
                {stopName(stop)}
              </Copy>
              {stop.stopCode ? (
                <Figures variant="small" tone="secondary">
                  Stop {stop.stopCode}
                </Figures>
              ) : null}
            </View>
            <Button label="Change stop" onPress={onBack} />
          </View>
          <Copy variant="label">Departures</Copy>
          {status ? (
            <Figures variant="small" tone="secondary">
              {status.label}
            </Figures>
          ) : null}
          {board.error ? (
            <Notice
              title={failureTitle(
                board.offline,
                rows.length > 0,
                "Showing the last board",
                "Departures unavailable",
              )}
              darken
              retry={board.refresh}
            >
              {updatedLine(board.error, board.updatedAt)}
            </Notice>
          ) : null}
          {status && !status.current && !board.error ? (
            <Notice title="Departures may be out of date" retry={board.refresh}>
              These times are from the last board Traein received.
            </Notice>
          ) : null}
          {board.kind === "loading" ? (
            <Skeleton label="Loading departures" />
          ) : null}
          {board.data && rows.length === 0 ? (
            <Notice title="No departures reported" retry={board.refresh}>
              Nothing due here soon, or live departures are briefly unavailable.
              Try again in a moment.
            </Notice>
          ) : null}
        </>
      }
      renderItem={renderDeparture}
    />
  );
}

export default function Buses() {
  const [finding, setFinding] = useState(false);
  const [stop, setStop] = useState<BusStop | null>(null);
  const [search, setSearch] = useState("");
  const clearStop = useCallback(() => setStop(null), []);
  const showStops = useCallback(() => setFinding(true), []);
  const showMap = useCallback(() => setFinding(false), []);

  if (stop) return <BusBoard stop={stop} onBack={clearStop} />;
  if (finding)
    return (
      <StopSearch
        search={search}
        setSearch={setSearch}
        onSelect={setStop}
        onMap={showMap}
      />
    );
  return <LiveBuses onStops={showStops} />;
}
