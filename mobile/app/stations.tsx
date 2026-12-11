import { memo, useCallback, useMemo, useState } from "react";
import { View } from "react-native";

import {
  dublinTime,
  feedCaption,
  railFeed,
  updatedLine,
  type Station,
  type StationEvent,
} from "../src/api";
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
  Skeleton,
  uniqueKeys,
  useBack,
  dueText,
  useNow,
} from "../src/ui";
import { useResource } from "../src/use-resource";

const railTime = (value: string | null) =>
  value && value !== "00:00:00" ? value.slice(0, 5) : null;

const minutesOf = (hhmm: string) =>
  Number(hhmm.slice(0, 2)) * 60 + Number(hhmm.slice(3, 5));

const stationKey = (station: Station) => station.stationCode;
const keyedRowKey = <T,>(row: { key: string; item: T }) => row.key;

// ADR-0005
function minutesUntil(hhmm: string, at: number) {
  const now = minutesOf(dublinTime.format(at));
  return ((minutesOf(hhmm) - now + 1440 + 60) % 1440) - 60;
}

const StationRow = memo(function StationRow({
  station,
  first,
  last,
  onSelect,
}: {
  station: Station;
  first: boolean;
  last: boolean;
  onSelect: (station: Station) => void;
}) {
  const colours = usePalette();
  const handlePress = useCallback(() => onSelect(station), [onSelect, station]);
  return (
    <View style={frameStyle(first, last, colours)}>
      <Row
        first={first}
        label={`${station.stationDesc}, ${station.stationCode}`}
        onPress={handlePress}
      >
        <Copy variant="label" style={{ flex: 1 }}>
          {station.stationDesc}
        </Copy>
        <Figures variant="small" tone="secondary">
          {station.stationCode}
        </Figures>
      </Row>
    </View>
  );
});

const RailRow = memo(function RailRow({
  event,
  scheduled,
  time,
  until,
  gone,
  mode,
  first,
  last,
}: {
  event: StationEvent;
  scheduled: string | null;
  time: string;
  until: number;
  gone: boolean;
  mode: "departures" | "arrivals";
  first: boolean;
  last: boolean;
}) {
  const colours = usePalette();
  const place = mode === "departures" ? event.destination : event.origin;
  const cancelled = /cancel/i.test(event.status ?? "");
  const due = gone ? null : dueText(until);
  const placeLabel = place
    ? mode === "departures"
      ? place
      : `From ${place}`
    : mode === "departures"
      ? "Destination unavailable"
      : "Origin unavailable";
  return (
    <View style={frameStyle(first, last, colours)}>
      <Row first={first}>
        {/* the delay label already says how late, so the second line
            is the countdown rather than the scheduled time */}
        <View
          style={{ width: 80, alignItems: "flex-end" }}
          accessible
          accessibilityLabel={[
            time,
            scheduled && scheduled !== time ? `scheduled ${scheduled}` : null,
            due,
          ]
            .filter(Boolean)
            .join(", ")}
        >
          <Figures>{time}</Figures>
          {due ? (
            <Figures variant="small" tone="secondary">
              {due}
            </Figures>
          ) : null}
        </View>
        <View style={{ flex: 1 }}>
          <Copy variant="label">{placeLabel}</Copy>
          <Copy variant="small" tone="secondary">
            {[event.trainCode, event.trainType].filter(Boolean).join(" · ")}
          </Copy>
        </View>
        <Delay
          minutes={event.lateMinutes}
          cancelled={cancelled}
          gone={gone ? (mode === "departures" ? "Departed" : "Arrived") : undefined}
        />
      </Row>
    </View>
  );
});

function RailBoard({
  station,
  onBack,
}: {
  station: Station;
  onBack: () => void;
}) {
  useBack(onBack);
  const api = useApi();
  const load = useCallback(
    (signal: AbortSignal) => api.stationBoard(station.stationCode, signal),
    [api, station.stationCode],
  );
  const board = useResource(load, { interval: 45_000 });
  const [mode, setMode] = useState<"departures" | "arrivals">("departures");

  const now = useNow();
  const events = board.data?.events;
  const boardFeed = railFeed(board.data?.feeds, "getStationDataByCodeXML");
  const rows = useMemo(
    () =>
      (events ?? [])
        .flatMap((event) => {
          const departure = mode === "departures";
          const expected = railTime(
            departure ? event.expectedDeparture : event.expectedArrival,
          );
          const scheduled = railTime(
            departure ? event.scheduledDeparture : event.scheduledArrival,
          );
          const time = expected ?? scheduled;
          if (!time) return [];
          const until = minutesUntil(time, now);
          // a minute of grace before calling it gone, on this board's own
          // time (departure or arrival)
          return [{ event, scheduled, time, until, gone: until < -1 }];
        })
        .sort((a, b) => Number(a.gone) - Number(b.gone) || a.until - b.until),
    [events, mode, now],
  );
  const keyed = useMemo(
    () => uniqueKeys(rows, (row) => `${row.event.trainCode}:${row.time}`),
    [rows],
  );
  const caption = feedCaption(boardFeed);
  const stale = !board.error && boardFeed?.stale;
  const renderEvent = useCallback(
    (row: (typeof keyed)[number], index: number) => (
      <RailRow
        event={row.item.event}
        scheduled={row.item.scheduled}
        time={row.item.time}
        until={row.item.until}
        gone={row.item.gone}
        mode={mode}
        first={index === 0}
        last={index === keyed.length - 1}
      />
    ),
    [keyed.length, mode],
  );

  return (
    <PagedList
      title="Stations"
      refresh={board.refresh}
      refreshing={board.refreshing}
      data={keyed}
      extraData={`${mode}:${now}`}
      keyExtractor={keyedRowKey}
      header={
        <>
          <View style={{ flexDirection: "row", alignItems: "center", gap: 12 }}>
            <View style={{ flex: 1 }}>
              <Copy variant="section" accessibilityRole="header">
                {station.stationDesc}
              </Copy>
              <Figures variant="small" tone="secondary">
                {station.stationCode}
                {caption ? ` · ${caption}` : ""}
              </Figures>
            </View>
            <Button label="Change station" onPress={onBack} />
          </View>
          <View style={{ flexDirection: "row", gap: 8 }}>
            <Button
              label="Departures"
              selected={mode === "departures"}
              onPress={() => setMode("departures")}
            />
            <Button
              label="Arrivals"
              selected={mode === "arrivals"}
              onPress={() => setMode("arrivals")}
            />
          </View>
          {board.error ? (
            <Notice
              title={failureTitle(
                board.offline,
                Boolean(events),
                "Showing the last board",
                "Station board unavailable",
              )}
              darken
              retry={board.refresh}
            >
              {updatedLine(board.error, board.updatedAt)}
            </Notice>
          ) : null}
          {stale ? (
            <Notice title="Station times may be out of date" retry={board.refresh}>
              {rows.length === 0
                ? "The station feed has stopped updating, so this board may be missing services."
                : "The station feed has stopped updating. Times below may be old."}
            </Notice>
          ) : null}
          {board.kind === "loading" ? (
            <Skeleton label="Loading station board" />
          ) : null}
          {events && rows.length === 0 && !stale ? (
            <Notice title={`No ${mode} reported`} retry={board.refresh}>
              Check the other board or try again in a moment.
            </Notice>
          ) : null}
        </>
      }
      renderItem={renderEvent}
    />
  );
}

function useStations() {
  const { stations } = useApi();
  return useResource(stations, { maxAge: 1_800_000 });
}

function StationSearch({
  list,
  onSelect,
  search,
  setSearch,
}: {
  list: ReturnType<typeof useStations>;
  onSelect: (station: Station) => void;
  search: string;
  setSearch: (search: string) => void;
}) {
  const needle = search.trim().toLocaleLowerCase("en-IE");
  const matches = useMemo(
    () =>
      (list.data ?? [])
        .filter((station) =>
          `${station.stationDesc} ${station.stationCode}`
            .toLocaleLowerCase("en-IE")
            .includes(needle),
        )
        .sort((a, b) => a.stationDesc.localeCompare(b.stationDesc, "en-IE")),
    [list.data, needle],
  );
  const renderStation = useCallback(
    (station: Station, index: number) => (
      <StationRow
        station={station}
        first={index === 0}
        last={index === matches.length - 1}
        onSelect={onSelect}
      />
    ),
    [matches.length, onSelect],
  );

  return (
    <PagedList
      title="Stations"
      refresh={list.refresh}
      refreshing={list.refreshing}
      data={matches}
      keyExtractor={stationKey}
      header={
        <>
          <Field
            label="Find a station"
            value={search}
            onChangeText={setSearch}
            placeholder="Station name or code"
            returnKeyType="search"
          />
          {list.error ? (
            <Notice
              title={failureTitle(
                list.offline,
                Boolean(list.data),
                "Showing the last station list",
                "Stations unavailable",
              )}
              darken
              retry={list.refresh}
            >
              {updatedLine(list.error, list.updatedAt)}
            </Notice>
          ) : null}
          {list.kind === "loading" ? <Skeleton label="Loading stations" /> : null}
          {list.data && matches.length === 0 ? (
            <Notice
              title={needle ? "No matching stations" : "No stations available"}
              retry={needle ? undefined : list.refresh}
            >
              {needle
                ? "Try another station name or code."
                : "Refresh to check for updates."}
            </Notice>
          ) : null}
          {matches.length > 0 ? (
            <Figures
              variant="small"
              tone="secondary"
              accessibilityLiveRegion="polite"
            >
              {`${matches.length} ${matches.length === 1 ? "station" : "stations"}`}
            </Figures>
          ) : null}
        </>
      }
      renderItem={renderStation}
    />
  );
}

export default function Stations() {
  const [station, setStation] = useState<Station | null>(null);
  const [search, setSearch] = useState("");
  // held here so picking a station and coming back doesn't refetch the list
  const list = useStations();
  const clearStation = useCallback(() => setStation(null), []);

  return station ? (
    <RailBoard station={station} onBack={clearStation} />
  ) : (
    <StationSearch
      list={list}
      search={search}
      setSearch={setSearch}
      onSelect={setStation}
    />
  );
}
