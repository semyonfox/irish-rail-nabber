import { lazy, Suspense, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  Link,
  Outlet,
  useLocation,
  useMatch,
  useNavigate,
  useSearchParams,
} from "react-router-dom";
import type { CombinedError } from "urql";
import DepartureFinder from "../components/DepartureFinder";
import Picker from "../components/Picker";
import Pocket from "../components/Pocket";
import RequestError from "../components/RequestError";
import SavedTrips from "../components/SavedTrips";
import type { LiveTrain, RailStation } from "../components/TrainMap";
import { Card, Empty, Icon, Segmented } from "../components/ui";
import {
  BUS_LIVE_OVERVIEW,
  BUS_ROUTES,
  BUS_SCHEDULED_ROUTE_SHAPES,
  BUS_STOPS,
  STATIONS,
} from "../graphql/queries";
import { busRoutePath, type BusRoute } from "../utils/busHistory";
import { lateness, useBusPlaces } from "../utils/busPlaces";
import { busSourceStatus, busUpdateAge, type BusRealtimeStatus } from "../utils/busRealtime";
import type { BusRouteShape } from "../utils/busShapes";
import { busVehicleRoute, type BusVehicle } from "../utils/busVehicles";
import { servicePath, stopPath, type Mode } from "../utils/paths";
import { searchOptions, type PickerOption } from "../utils/pickerSearch";
import { readStations } from "../utils/savedStations";
import { readTrips } from "../utils/savedTrips";
import { stopMeta, stopName, useBusStops, type BusStop } from "../utils/useBusStops";
import { useLiveRail } from "../utils/useLiveRail";
import { usePollingQuery } from "../utils/usePollingQuery";
import { useTrainJourney, type TrainJourney } from "../utils/useTrainJourney";
import "./live.css";

const TrainMap = lazy(() => import("../components/TrainMap"));
const BusVehicleMap = lazy(() => import("../components/BusVehicleMap"));

type Station = RailStation & { mainCode: string };

/** what the map already polls, shared with the page open in the pocket */
export interface LiveMapData {
  trains: LiveTrain[];
  vehicles: BusVehicle[];
  journey: TrainJourney;
  journeyNotice: ReactNode;
}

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
  onFind,
}: {
  stations: Station[] | undefined;
  trains: { trainCode: string; direction: string | null }[];
  vehicles: BusVehicle[];
  now: number;
  onOpen: (open: boolean) => void;
  onFind: (path: string) => void;
}) {
  const [params, setParams] = useSearchParams();
  const [open, setOpen] = useState(params.has("find"));
  const [search, setSearch] = useState("");
  const typed = search.trim();
  const stopQuery = useBusStops(search, !open || !typed);
  const [routeQuery] = usePollingQuery<{ busRoutes: BusRoute[] }>({
    query: BUS_ROUTES,
    variables: { search: stopQuery.settledSearch, limit: 12 },
    pause: !open || !stopQuery.settledSearch,
  });
  const place = useBusPlaces(!open);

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
    if (!typed) return [...saved, ...stationOptions, ...trainOptions];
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
    const stops =
      stopQuery.operation?.variables?.search === typed
        ? (stopQuery.data?.busStops ?? []).slice(0, 12).map((stop) => ({
            value: stopPath("bus", stop.stopId),
            label: stopName(stop),
            meta: stopMeta(stop),
            group: "Bus stops",
          }))
        : [];
    const routes =
      routeQuery.operation?.variables?.search === typed
        ? (routeQuery.data?.busRoutes ?? []).map((route) => ({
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
  const waiting =
    typed &&
    options.length === 0 &&
    (typed !== stopQuery.settledSearch || stopQuery.fetching || routeQuery.fetching);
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
      onChange={({ value }) => onFind(value)}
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

function JourneyNotice({ journey, now }: { journey: TrainJourney; now: number }) {
  const { stops, askedAt, late, error, retry } = journey;
  const minutes = askedAt === undefined ? 0 : Math.floor((now - askedAt) / 60_000);
  return (
    <>
      {error ? (
        <RequestError
          error={error}
          title={stops ? "Couldn’t refresh. Showing the last report." : "Train unavailable"}
          onRetry={retry}
        />
      ) : null}
      {late && (stops || !error) ? (
        <p className="tone-block px-4 py-3 text-sm" data-tone="warn" role="status">
          {stops
            ? `These times may be out of date. Last checked ${minutes || 1} min ago.`
            : "This train is taking a while to load. Still trying."}
        </p>
      ) : null}
    </>
  );
}

function Departures({
  mode,
  now,
  stations,
  error,
  retry,
}: {
  mode: Mode;
  now: number;
  stations: Station[] | undefined;
  error: CombinedError | undefined;
  retry: () => void;
}) {
  const [trips] = useState(readTrips);
  return (
    <>
      <header className="live-heading">
        <h2>Where to?</h2>
      </header>
      <SavedTrips trips={trips} now={now} />
      <SavedStops />
      <DepartureFinder
        initialMode={mode}
        stations={stations}
        error={error}
        retry={retry}
        saved={trips}
      />
    </>
  );
}

export default function Live() {
  const navigate = useNavigate();
  const { pathname, search } = useLocation();
  const [params] = useSearchParams();
  const stopMatch = useMatch("/stop/:mode/:id");
  const serviceMatch = useMatch("/live/:mode/:id");
  const picked = (stopMatch ?? serviceMatch)?.params;
  const mode: Mode = (picked?.mode ?? params.get("mode")) === "bus" ? "bus" : "rail";
  const buses = mode === "bus";
  const departures = !picked && params.has("departures");
  const view = picked ? pathname : departures ? "departures" : "";
  const serviceId = serviceMatch?.params.id;
  const stopId = stopMatch?.params.id ?? params.get("stop") ?? undefined;

  const [searching, setSearching] = useState(params.has("find"));
  const [found, setFound] = useState<string>();
  const closer = found === pathname + search;
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 10_000);
    return () => clearInterval(timer);
  }, []);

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
    pause: !buses && !searching,
    pollInterval: 15_000,
  });
  const trains = useMemo(() => rail?.liveTrains ?? [], [rail?.liveTrains]);
  const vehicles = useMemo(() => bus?.busVehicles ?? [], [bus?.busVehicles]);
  const stations = useMemo(() => stationData?.stations ?? [], [stationData?.stations]);

  const trainCode = buses ? undefined : serviceId?.toUpperCase();
  const journey = useTrainJourney(
    trainCode,
    params.get("date") ?? undefined,
    trains.find((item) => item.trainCode === trainCode)?.trainDate,
    now,
  );
  const journeyNotice = trainCode ? <JourneyNotice journey={journey} now={now} /> : null;
  const shared: LiveMapData = { trains, vehicles, journey, journeyNotice };
  const stationCode = buses ? undefined : stopId?.toUpperCase();
  const vehicle = buses ? vehicles.find((item) => item.tripId === serviceId) : undefined;
  const [{ data: stopData }] = usePollingQuery<{ busStops: BusStop[] }>({
    query: BUS_STOPS,
    variables: { search: stopId, limit: 5 },
    pause: !buses || !stopId,
  });
  const shapeStop = serviceId ? (vehicle?.stopId ?? stopId) : stopId;
  const [{ data: shapeData }] = usePollingQuery<{ busScheduledRouteShapes: BusRouteShape[] }>({
    query: BUS_SCHEDULED_ROUTE_SHAPES,
    variables: { stopId: shapeStop, limit: 24 },
    pause: !buses || !shapeStop,
  });
  // a stop keeps the routes that call there, a bus keeps the way it's going
  const shapes = useMemo(() => {
    const own = shapeData?.busScheduledRouteShapes ?? [];
    if (vehicle)
      return own.filter((shape) =>
        vehicle.shapeId ? shape.shapeId === vehicle.shapeId : shape.routeId === vehicle.routeId,
      );
    return shapeStop && own.length > 0 ? own : (bus?.busLiveRouteShapes ?? []);
  }, [bus?.busLiveRouteShapes, shapeData, shapeStop, vehicle]);

  const pocketRef = useRef<HTMLElement>(null);
  const departuresRef = useRef<HTMLButtonElement>(null);
  const opener = useRef<HTMLElement | null>(null);
  const shownView = useRef(view);
  useEffect(() => {
    if (shownView.current === view) return;
    const opening = !shownView.current;
    shownView.current = view;
    if (view) {
      const active = document.activeElement;
      if (opening) opener.current = active instanceof HTMLElement ? active : null;
      pocketRef.current?.focus({ preventScroll: true });
    } else {
      const back = opener.current;
      const usable = back?.isConnected && back !== document.body;
      (usable ? back : departuresRef.current)?.focus({ preventScroll: true });
    }
  }, [view]);

  function home(next: Mode, withDepartures: boolean) {
    const query = new URLSearchParams();
    if (next === "bus") query.set("mode", "bus");
    if (withDepartures) query.set("departures", "");
    return query.size ? `/?${query}` : "/";
  }
  const close = () => void navigate(home(mode, false));

  const positions = busSourceStatus(bus?.busRealtimeStatus ?? null, "vehicles", now);
  const trainFeed = rail?.railFeedStatus?.find((feed) => feed.endpoint === "getCurrentTrainsXML");
  const error = buses ? busError : railError;
  const notice = buses
    ? !bus || positions?.isLive
      ? undefined
      : outOfDate("Bus", positions?.lastSuccessAt, now)
    : trainFeed?.stale
      ? outOfDate("Train", trainFeed.lastSuccessAt, now)
      : rail && trains.length === 0
        ? "No trains listed right now. Departures still work."
        : undefined;

  return (
    <div
      className={buses ? "map-page bus-page" : "map-page"}
      onKeyDown={(event) => {
        if (event.key === "Escape" && view && !event.defaultPrevented) close();
      }}
    >
      <div className="map-side">
        <div className="map-controls">
          {picked ? null : <h1 className="sr-only">Live map</h1>}
          <Search
            stations={stationData?.stations}
            trains={trains}
            vehicles={vehicles}
            now={now}
            onOpen={setSearching}
            onFind={(path) => {
              setFound(path);
              void navigate(path);
            }}
          />
          <div className="map-choices">
            <Segmented
              label="Show on the map"
              options={[
                { value: "rail", label: "Trains" },
                { value: "bus", label: "Buses" },
              ]}
              value={mode}
              onChange={(next) => void navigate(home(next, departures))}
            />
            <button
              ref={departuresRef}
              type="button"
              className="btn btn-quiet"
              aria-expanded={departures}
              onClick={() => void navigate(home(mode, !departures))}
            >
              <Icon name="bookmark" />
              Departures
            </button>
          </div>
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
          {notice && !error ? (
            <p className="tone-block map-note px-4 py-3 text-sm" data-tone="warn" role="status">
              {notice}
            </p>
          ) : null}
        </div>
        {view ? (
          <Pocket
            key={view}
            ref={pocketRef}
            label={departures ? "Departures" : stopMatch ? "Stop details" : "Service details"}
            onClose={close}
          >
            {departures ? (
              <Departures
                key={mode}
                mode={mode}
                now={now}
                stations={stationData?.stations}
                error={stationError}
                retry={() => retryStations({ requestPolicy: "network-only" })}
              />
            ) : (
              <Suspense
                fallback={
                  <>
                    {journeyNotice}
                    <Empty>Loading…</Empty>
                  </>
                }
              >
                <Outlet context={shared} />
              </Suspense>
            )}
          </Pocket>
        ) : null}
      </div>
      <Suspense fallback={null}>
        {buses ? (
          <BusVehicleMap
            vehicles={vehicles}
            routeShapes={shapes}
            selected={vehicle}
            stop={stopId ? stopData?.busStops.find((item) => item.stopId === stopId) : undefined}
            closer={closer}
            linkTo={(item) => servicePath("bus", item.tripId ?? "", { route: item.routeId })}
          />
        ) : (
          <TrainMap
            trains={trains}
            stations={stations}
            selectedTrainCode={trainCode}
            journey={journey.stops}
            selectedStationCode={
              stations.find((item) => item.stationCode === stationCode)?.mainCode ?? stationCode
            }
            closer={closer}
            onTrainClick={(code) => void navigate(servicePath("rail", code))}
            onStationClick={(station) => void navigate(stopPath("rail", station.stationCode))}
          />
        )}
      </Suspense>
    </div>
  );
}
