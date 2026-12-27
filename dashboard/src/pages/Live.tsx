import { lazy, Suspense, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import Picker from "../components/Picker";
import RequestError from "../components/RequestError";
import SavedTrips from "../components/SavedTrips";
import SplitPage from "../components/SplitPage";
import type { RailStation } from "../components/TrainMap";
import { Card, Empty, Icon, Segmented } from "../components/ui";
import { BUS_LIVE_OVERVIEW, BUS_ROUTES, STATIONS } from "../graphql/queries";
import { busRoutePath, type BusRoute } from "../utils/busHistory";
import { lateness, useBusPlaces } from "../utils/busPlaces";
import { busSourceStatus, busUpdateAge, type BusRealtimeStatus } from "../utils/busRealtime";
import type { BusRouteShape } from "../utils/busShapes";
import { busVehicleRoute, type BusVehicle } from "../utils/busVehicles";
import { servicePath, stopPath, type Mode } from "../utils/paths";
import { searchOptions, type PickerOption } from "../utils/pickerSearch";
import { readStations } from "../utils/savedStations";
import { readTrips } from "../utils/savedTrips";
import { stopMeta, stopName, useBusStops } from "../utils/useBusStops";
import { useLiveRail } from "../utils/useLiveRail";
import { usePollingQuery } from "../utils/usePollingQuery";

const TrainMap = lazy(() => import("../components/TrainMap"));
const BusVehicleMap = lazy(() => import("../components/BusVehicleMap"));

type Station = RailStation & { mainCode: string };

interface BusLive {
  busRealtimeStatus: BusRealtimeStatus;
  busVehicles: BusVehicle[];
  busLiveRouteShapes: BusRouteShape[];
}

function trainName(direction: string | null) {
  return direction?.trim() || "Route not reported";
}

function Search({
  stations,
  trains,
  vehicles,
  now,
  onOpen,
}: {
  stations: Station[] | undefined;
  trains: { trainCode: string; direction: string | null }[];
  vehicles: BusVehicle[];
  now: number;
  onOpen: (open: boolean) => void;
}) {
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const [open, setOpen] = useState(params.has("find"));
  const [search, setSearch] = useState("");
  const {
    data: stopData,
    error: stopError,
    fetching,
    settledSearch,
  } = useBusStops(search, !open || !search.trim());
  const [{ data: routeData }] = usePollingQuery<{ busRoutes: BusRoute[] }>({
    query: BUS_ROUTES,
    variables: { search: settledSearch, limit: 12 },
    pause: !open || !settledSearch,
  });
  const place = useBusPlaces(!open);
  const typed = search.trim();
  const settled = typed === settledSearch;

  const saved: PickerOption[] = (["rail", "bus"] as const).flatMap((mode) =>
    readStations(mode).map((item) => ({
      value: stopPath(mode, item.stationCode),
      label: item.stationDesc,
      meta: mode === "rail" ? "Station" : "Bus stop",
      group: "Saved",
    })),
  );
  const stationOptions = (stations ?? [])
    .filter((station) => station.stationCode === station.mainCode)
    .map((station) => ({
      value: stopPath("rail", station.stationCode),
      label: station.stationDesc,
      meta: station.stationCode,
      group: "Stations",
    }));
  const trainOptions = trains.map((train) => ({
    value: servicePath("rail", train.trainCode),
    label: trainName(train.direction),
    meta: train.trainCode,
    group: "Trains running now",
  }));

  function found() {
    if (!typed) return [...saved, ...stationOptions];
    const buses = vehicles.flatMap((vehicle) => {
      if (!vehicle.tripId) return [];
      const where = place(vehicle, now);
      const fleet = vehicle.vehicleLabel || vehicle.vehicleId;
      return [
        {
          value: servicePath("bus", vehicle.tripId, { route: vehicle.routeId }),
          group: `${busVehicleRoute(vehicle)} to ${vehicle.headsign || "a destination not reported"}`,
          label: where.label,
          meta: lateness(where.delayMinutes),
          detail: fleet ? `Bus ${fleet}` : undefined,
        },
      ];
    });
    const stops = settled
      ? (stopData?.busStops ?? []).slice(0, 12).map((stop) => ({
          value: stopPath("bus", stop.stopId),
          label: stopName(stop),
          meta: stopMeta(stop),
          group: "Bus stops",
        }))
      : [];
    const routes = settled
      ? (routeData?.busRoutes ?? []).map((route) => ({
          value: busRoutePath(route.feedVersionId, route.routeId),
          label: `${route.routeShortName || "Bus"} ${route.routeLongName ?? ""}`,
          meta: route.operatorName ?? undefined,
          group: "Bus routes and how late they run",
        }))
      : [];
    const live = searchOptions(buses, typed, true).slice(0, 40);
    const number = /^\d/.test(typed);
    const rail = [
      ...searchOptions(stationOptions, typed).slice(0, 8),
      ...searchOptions(trainOptions, typed).slice(0, 8),
    ];
    return number
      ? [...live, ...routes, ...stops, ...rail]
      : [...rail, ...stops, ...live, ...routes];
  }

  const options = open ? found() : [];
  const waiting = typed && options.length === 0 && (!settled || fetching) && !stopError;
  return (
    <Picker
      ordered
      label="Find a stop, station, route or train"
      className="control picker-trigger live-search"
      value=""
      options={waiting || (!typed && !stations) ? undefined : options}
      placeholder="Stop, station, route or train"
      emptyText="Nothing matches. Try a stop name, a route number or a station."
      open={open}
      onSearch={setSearch}
      onOpenChange={(next) => {
        setOpen(next);
        if (!next && params.has("find")) {
          const query = new URLSearchParams(params);
          query.delete("find");
          setParams(query, { replace: true });
        }
        onOpen(next);
      }}
      onChange={({ value }) => void navigate(value)}
    >
      <Icon name="search" />
      <span className="picker-value">Stop, station, route or train</span>
    </Picker>
  );
}

function SavedStops() {
  const saved = (["rail", "bus"] as const).flatMap((mode) =>
    readStations(mode).map((item) => ({ ...item, mode })),
  );
  if (saved.length === 0) return null;
  return (
    <Card title="Your stops">
      {saved.map((item) => (
        <Link
          key={`${item.mode}-${item.stationCode}`}
          className="go-row"
          to={stopPath(item.mode, item.stationCode)}
        >
          <Icon name={item.mode === "bus" ? "bus" : "pin"} className="size-5 text-muted" />
          <strong>{item.stationDesc}</strong>
          <Icon name="arrow" className="size-4 text-muted" />
        </Link>
      ))}
    </Card>
  );
}

function outOfDate(kind: string, updatedAt: string | null | undefined, now: number) {
  const known = updatedAt && now >= Date.parse(updatedAt);
  return `${kind} positions are out of date.${known ? ` Last update: ${busUpdateAge(updatedAt, now)}.` : ""}`;
}

export default function Live() {
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const mode: Mode = params.get("mode") === "bus" ? "bus" : "rail";
  const [searching, setSearching] = useState(params.has("find"));
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 10_000);
    return () => clearInterval(timer);
  }, []);
  const [trips] = useState(readTrips);

  const [{ data: rail, error: railError }, retryRail] = useLiveRail();
  const [{ data: stationData, error: stationError }, retryStations] = usePollingQuery<{
    stations: Station[];
  }>({ query: STATIONS });
  const [{ data: bus, error: busError }, retryBus] = usePollingQuery<BusLive>({
    query: BUS_LIVE_OVERVIEW,
    variables: {
      stopId: "",
      includeBoard: false,
      includeVehicles: true,
      includeShapes: true,
      includeDelays: false,
      vehicleLimit: 2_000,
      shapeLimit: 100,
    },
    pause: mode === "rail" && !searching,
    pollInterval: 15_000,
  });
  const trains = rail?.liveTrains ?? [];
  const vehicles = useMemo(() => bus?.busVehicles ?? [], [bus?.busVehicles]);
  const buses = mode === "bus";
  const positions = busSourceStatus(bus?.busRealtimeStatus ?? null, "vehicles", now);
  const trainFeed = rail?.railFeedStatus?.find((feed) => feed.endpoint === "getCurrentTrainsXML");
  const error = buses ? busError : railError;
  const notice = buses
    ? !bus || positions?.isLive
      ? undefined
      : outOfDate("Bus", positions?.lastSuccessAt, now)
    : trainFeed?.stale
      ? outOfDate("Train", trainFeed.lastSuccessAt, now)
      : undefined;
  const running = [...trains].sort((left, right) =>
    trainName(left.direction).localeCompare(trainName(right.direction), "en-IE"),
  );

  return (
    <SplitPage
      mapOpen={buses}
      map={
        <>
          <Suspense fallback={null}>
            {buses ? (
              <BusVehicleMap
                vehicles={vehicles}
                routeShapes={bus?.busLiveRouteShapes ?? []}
                linkTo={(vehicle) =>
                  servicePath("bus", vehicle.tripId ?? "", { route: vehicle.routeId })
                }
              />
            ) : (
              <TrainMap
                trains={trains}
                stations={stationData?.stations ?? []}
                onTrainClick={(code) => void navigate(servicePath("rail", code))}
                onStationClick={(station) => void navigate(stopPath("rail", station.stationCode))}
              />
            )}
          </Suspense>
          <div className="map-switch">
            <Segmented
              label="Show on the map"
              options={[
                { value: "rail", label: "Trains" },
                { value: "bus", label: "Buses" },
              ]}
              value={mode}
              onChange={(next) =>
                setParams(next === "bus" ? { mode: "bus" } : {}, { replace: true })
              }
            />
          </div>
        </>
      }
    >
      <h1 className="split-title">
        Where to<em>?</em>
      </h1>
      <Search
        stations={stationData?.stations}
        trains={trains}
        vehicles={vehicles}
        now={now}
        onOpen={setSearching}
      />
      {stationError && !stationData ? (
        <RequestError
          error={stationError}
          title="Couldn’t load stations"
          onRetry={() => retryStations({ requestPolicy: "network-only" })}
        />
      ) : null}
      {error ? (
        <RequestError
          error={error}
          title={buses ? "Live buses unavailable" : "Live trains unavailable"}
          onRetry={() => (buses ? retryBus : retryRail)({ requestPolicy: "network-only" })}
        />
      ) : null}
      {notice ? (
        <p className="tone-block px-4 py-3 text-sm" data-tone="warn" role="status">
          {notice}
        </p>
      ) : null}
      <SavedTrips trips={trips} now={now} />
      <SavedStops />
      {trips.length === 0 ? (
        <p className="text-sm text-muted">
          Take the same journey often? <Link to="/trip">Save it as a trip</Link> and the next
          departure shows here.
        </p>
      ) : null}
      <Card title="Trains running now">
        {running.map((train) => (
          <Link
            key={`${train.trainCode}-${train.trainDate}`}
            className="go-row is-short"
            to={servicePath("rail", train.trainCode, { date: train.trainDate })}
          >
            <span className="chip">{train.trainCode}</span>
            <strong>{trainName(train.direction)}</strong>
            <Icon name="arrow" className="size-4 text-muted" />
          </Link>
        ))}
        {running.length === 0 ? (
          <Empty className="!min-h-28">
            {rail
              ? "No trains are running right now."
              : railError
                ? "No list to show."
                : "Loading…"}
          </Empty>
        ) : null}
      </Card>
    </SplitPage>
  );
}
