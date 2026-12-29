import { useCallback, useMemo, useState } from "react";
import { View } from "react-native";

import { clock, type BusStop } from "../src/api";
import {
  BusAttribution,
  BusRoute,
  BusStopSearch,
  stopName,
} from "../src/bus-stops";
import { wholeNetwork, type MapTarget } from "../src/map-data";
import { MapScreen } from "../src/map-screen";
import { useApi } from "../src/session";
import { Sheet } from "../src/sheet";
import {
  Button,
  Card,
  Copy,
  Delay,
  Figures,
  Notice,
  Row,
  Screen,
  Skeleton,
  useBack,
  dueText,
  useNow,
  useTimeColumn,
} from "../src/ui";
import { useResource } from "../src/use-resource";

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

const ntaCredits = [
  ["NTA", "https://data.gov.ie/dataset/nta-gtfs"],
  ["CC BY 4.0", "https://creativecommons.org/licenses/by/4.0/"],
] as const;

function LiveBuses({ onStops }: { onStops: () => void }) {
  const { busPositions } = useApi();
  const live = useResource(busPositions, { interval: 60_000 });
  const [selectedId, setSelectedId] = useState<string>();
  const [target, setTarget] = useState<MapTarget>(wholeNetwork);
  const lastSuccess = live.data?.lastSuccess;
  // ADR-0004
  const age =
    lastSuccess && live.data
      ? live.data.receivedAt - Date.parse(lastSuccess)
      : NaN;
  const current = Number.isFinite(age) && age > -60_000 && age < 240_000;
  const buses = useMemo(
    () =>
      (live.data?.vehicles ?? []).flatMap((vehicle, index) => {
        if (vehicle.latitude === 0 && vehicle.longitude === 0) return [];
        const route = routeName(vehicle.routeShortName, vehicle.routeId);
        return [
          {
            // the feed hands entityId to a different bus on every update
            id: vehicle.vehicleId || [vehicle.entityId, index].join(":"),
            latitude: vehicle.latitude,
            longitude: vehicle.longitude,
            label: [`Bus ${route}`, vehicle.headsign]
              .filter(Boolean)
              .join(" to "),
            caption: route,
            route,
            headsign: vehicle.headsign,
            operator: vehicle.operatorName,
          },
        ];
      }),
    [live.data?.vehicles],
  );
  const selected = buses.find(({ id }) => id === selectedId);
  const close = () => setSelectedId(undefined);
  useBack(selected ? close : undefined);
  const updated = clock(lastSuccess ?? null);

  return (
    <MapScreen
      map={{
        points: buses,
        mode: "bus",
        selected,
        onSelect: setSelectedId,
        target,
      }}
      search={{
        label: "Find a bus stop",
        hint: "Stop name or number",
        onPress: onStops,
      }}
      status={
        live.kind === "loading"
          ? "Loading buses…"
          : buses.length
            ? `${buses.length} buses${updated ? ` at ${updated}` : ""}`
            : "No bus positions reported"
      }
      problem={
        live.error
          ? {
              title: buses.length
                ? `Showing buses from ${updated ?? "earlier"}`
                : "Buses unavailable",
              detail: live.error,
            }
          : live.data && !current
            ? {
                title: "Waiting for the NTA feed",
                detail: buses.length
                  ? "These positions may be out of date. You can still look up a stop."
                  : "You can still look up a stop.",
              }
            : undefined
      }
      onRefresh={live.refresh}
      refreshing={live.refreshing}
      reframe={
        selected
          ? {
              label: "Centre on this bus",
              onPress: () =>
                setTarget({
                  positions: [[selected.longitude, selected.latitude]],
                  zoom: 14,
                }),
            }
          : {
              label: "Show the whole country",
              onPress: () => setTarget({ ...wholeNetwork }),
            }
      }
      sources={ntaCredits}
      sheet={
        selected ? (
          <Sheet
            key={selected.id}
            title={selected.headsign || `Bus ${selected.route}`}
            detail={
              <View
                style={{
                  flexDirection: "row",
                  flexWrap: "wrap",
                  alignItems: "center",
                  gap: 8,
                }}
              >
                <BusRoute route={selected.route} />
                {selected.operator ? (
                  <Copy variant="small" tone="secondary">
                    {selected.operator}
                  </Copy>
                ) : null}
              </View>
            }
            onClose={close}
          >
            <Copy tone="secondary">
              A bus’s delay is worked out stop by stop. Look up yours to see
              when it’s due.
            </Copy>
            <View style={{ alignItems: "flex-start" }}>
              <Button label="Find a bus stop" onPress={onStops} />
            </View>
          </Sheet>
        ) : null
      }
    />
  );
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
  return (
    <Screen title="Buses">
      <View style={{ alignItems: "flex-start" }}>
        <Button label="Back to map" onPress={onMap} />
      </View>
      <BusStopSearch
        search={search}
        setSearch={setSearch}
        onSelect={onSelect}
      />
    </Screen>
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
  const timeColumn = useTimeColumn();

  return (
    <Screen title="Buses" refresh={board.refresh} refreshing={board.refreshing}>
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
      {board.error ? (
        <Notice
          title={
            board.data ? "Showing the last board" : "Departures unavailable"
          }
          darken
          retry={board.refresh}
        >
          {board.error}
        </Notice>
      ) : null}
      {board.kind === "loading" ? (
        <Skeleton label="Loading departures" />
      ) : null}
      {board.data?.length === 0 ? (
        <Notice title="No departures reported" retry={board.refresh}>
          Nothing due here soon, or live departures are briefly unavailable. Try
          again in a moment.
        </Notice>
      ) : null}
      {board.data?.length ? (
        <Card>
          {board.data.map((bus, index) => {
            const time = clock(bus.expectedTime) ?? clock(bus.scheduledTime);
            const at = Date.parse(bus.expectedTime ?? bus.scheduledTime ?? "");
            const due = Number.isFinite(at)
              ? dueText(Math.round((at - now) / 60_000))
              : null;
            const route = routeName(bus.routeShortName, bus.routeId);
            const cancelled = /cancel|skip|delet/i.test(
              bus.scheduleRelationship ?? "",
            );
            return (
              <Row
                key={`${bus.entityId ?? bus.tripId}:${bus.serviceDate}:${bus.scheduledTime ?? bus.expectedTime}:${index}`}
                first={index === 0}
              >
                <View
                  style={timeColumn}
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
                  <BusRoute route={route} />
                  <Copy variant="label">
                    {bus.headsign ||
                      bus.routeLongName ||
                      "Destination unavailable"}
                  </Copy>
                  {bus.operatorName ? (
                    <Copy variant="small" tone="secondary">
                      {bus.operatorName}
                    </Copy>
                  ) : null}
                </View>
                <Delay
                  minutes={busDelay(bus)}
                  cancelled={cancelled}
                  // ADR-0004
                  scheduled={
                    busDelay(bus) == null &&
                    bus.scheduledTime != null &&
                    (bus.expectedTime == null ||
                      bus.expectedTime === bus.scheduledTime)
                  }
                />
              </Row>
            );
          })}
        </Card>
      ) : null}
      <BusAttribution />
    </Screen>
  );
}

export default function Buses() {
  const [finding, setFinding] = useState(false);
  const [stop, setStop] = useState<BusStop | null>(null);
  // keep the query when returning from a stop board
  const [search, setSearch] = useState("");

  if (stop) return <BusBoard stop={stop} onBack={() => setStop(null)} />;
  if (finding)
    return (
      <StopSearch
        search={search}
        setSearch={setSearch}
        onSelect={setStop}
        onMap={() => setFinding(false)}
      />
    );
  return <LiveBuses onStops={() => setFinding(true)} />;
}
