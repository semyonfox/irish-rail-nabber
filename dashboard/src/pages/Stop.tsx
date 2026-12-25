import { lazy, Suspense, useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import BusAttribution from "../components/BusAttribution";
import RequestError from "../components/RequestError";
import SplitPage from "../components/SplitPage";
import { Card, DelayPill, Empty, Icon, Segmented } from "../components/ui";
import {
  BUS_LIVE_OVERVIEW,
  BUS_SCHEDULED_ROUTE_SHAPES,
  BUS_STOPS,
  STATION_BOARD,
  STATIONS,
  type StationBoardData,
  type StationEvent,
} from "../graphql/queries";
import type { RailStation } from "../components/TrainMap";
import type { BusRouteShape } from "../utils/busShapes";
import type { BusVehicle } from "../utils/busVehicles";
import { formatTime } from "../utils/format";
import { servicePath, type Mode } from "../utils/paths";
import { readStations, toggleStation } from "../utils/savedStations";
import { nextDepartureLabel, tripTime } from "../utils/trip";
import { stopMeta, stopName, type BusStop } from "../utils/useBusStops";
import { usePollingQuery } from "../utils/usePollingQuery";

const TrainMap = lazy(() => import("../components/TrainMap"));
const BusVehicleMap = lazy(() => import("../components/BusVehicleMap"));
const BusHistoryPanel = lazy(() => import("../components/BusHistoryPanel"));

interface BusDeparture {
  tripId: string | null;
  routeId: string | null;
  routeShortName: string | null;
  routeLongName: string | null;
  operatorName: string | null;
  headsign: string | null;
  serviceDate: string | null;
  scheduledTime: string | null;
  expectedTime: string | null;
  delaySeconds: number | null;
  fetchedAt: string;
}

function StopHeader({
  mode,
  id,
  name,
  meta,
}: {
  mode: Mode;
  id: string;
  name: string;
  meta: string;
}) {
  const [saved, setSaved] = useState(() =>
    readStations(mode).some((item) => item.stationCode === id),
  );
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    document.title = `${name} · traein`;
    return () => {
      document.title = "traein";
    };
  }, [name]);
  return (
    <header>
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="eyebrow">{meta}</p>
          <h1 className="split-title">{name}</h1>
        </div>
        <button
          type="button"
          className="btn btn-quiet min-h-11 shrink-0"
          aria-pressed={saved}
          onClick={() => {
            const stored = toggleStation({ stationCode: id, stationDesc: name }, mode);
            setFailed(!stored);
            if (stored) setSaved(!saved);
          }}
        >
          <Icon name="bookmark" />
          {saved ? "Saved" : "Save"}
        </button>
      </div>
      {failed ? <p role="status">This browser blocked saving, so the stop wasn’t kept.</p> : null}
    </header>
  );
}

function railTime(event: StationEvent, arrivals: boolean) {
  return arrivals
    ? { expected: event.expectedArrival, scheduled: event.scheduledArrival }
    : { expected: event.expectedDeparture, scheduled: event.scheduledDeparture };
}

function RailStop({ code }: { code: string }) {
  const [board, setBoard] = useState<"departures" | "arrivals">("departures");
  const [{ data: stationData }] = usePollingQuery<{
    stations: (RailStation & { mainCode: string })[];
  }>({ query: STATIONS });
  const known = stationData?.stations.find((item) => item.stationCode === code);
  const main = known?.mainCode ?? code;
  const [{ data, error }, retry] = usePollingQuery<StationBoardData>({
    query: STATION_BOARD,
    variables: { stationCode: main, limit: 60 },
    pollInterval: 10_000,
  });
  const arrivals = board === "arrivals";
  const events = (data?.stationBoard ?? [])
    .filter((event) => {
      const { expected, scheduled } = railTime(event, arrivals);
      return expected || scheduled;
    })
    .sort((left, right) => (left.dueIn ?? 9999) - (right.dueIn ?? 9999));

  if (stationData && !known) return <Empty>No station has the code {code}.</Empty>;
  return (
    <SplitPage
      map={
        <Suspense fallback={null}>
          <TrainMap trains={[]} stations={stationData?.stations ?? []} selectedStationCode={main} />
        </Suspense>
      }
    >
      <StopHeader
        key={known?.stationDesc}
        mode="rail"
        id={main}
        name={known?.stationDesc ?? code}
        meta="Station"
      />
      <Segmented
        label="Station board"
        options={[
          { value: "departures", label: "Departures" },
          { value: "arrivals", label: "Arrivals" },
        ]}
        value={board}
        onChange={setBoard}
      />
      {error ? (
        <RequestError
          error={error}
          title={data ? "Couldn’t refresh. Showing the last board." : "Station board unavailable"}
          onRetry={() => retry({ requestPolicy: "network-only" })}
        />
      ) : null}
      <Card>
        {events.map((event) => {
          const { expected, scheduled } = railTime(event, arrivals);
          return (
            <Link
              key={`${event.trainCode}-${scheduled}`}
              className="go-row"
              to={servicePath("rail", event.trainCode, { stop: main })}
            >
              <time>{formatTime(expected ?? scheduled)}</time>
              <span>
                <strong>
                  {arrivals ? `From ${event.origin ?? "unknown"}` : (event.destination ?? "Train")}
                </strong>
                <small>
                  {[
                    event.dueIn === 0
                      ? "Due now"
                      : event.dueIn != null && event.dueIn > 0
                        ? `In ${event.dueIn} min`
                        : null,
                    expected && scheduled && formatTime(expected) !== formatTime(scheduled)
                      ? `scheduled ${formatTime(scheduled)}`
                      : null,
                    event.lastLocation,
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </small>
              </span>
              <DelayPill minutes={event.lateMinutes} />
            </Link>
          );
        })}
        {events.length === 0 ? (
          <Empty className="!min-h-40">
            {data ? `No ${board} listed right now.` : error ? "No board to show." : "Loading…"}
          </Empty>
        ) : null}
      </Card>
    </SplitPage>
  );
}

function BusStopPage({ stopId }: { stopId: string }) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 10_000);
    return () => clearInterval(timer);
  }, []);
  const [usual, setUsual] = useState(false);
  const [{ data: stopData }] = usePollingQuery<{ busStops: BusStop[] }>({
    query: BUS_STOPS,
    variables: { search: stopId, limit: 5 },
  });
  const stop = stopData?.busStops.find((item) => item.stopId === stopId);
  const [{ data, error }, retry] = usePollingQuery<{
    busStopBoard: BusDeparture[];
    busVehicles: BusVehicle[];
  }>({
    query: BUS_LIVE_OVERVIEW,
    variables: {
      stopId,
      includeBoard: true,
      includeVehicles: true,
      includeShapes: false,
      includeDelays: false,
      boardLimit: 30,
      vehicleLimit: 2_000,
    },
    pollInterval: 15_000,
  });
  const [{ data: shapes }] = usePollingQuery<{ busScheduledRouteShapes: BusRouteShape[] }>({
    query: BUS_SCHEDULED_ROUTE_SHAPES,
    variables: { stopId, limit: 24 },
  });
  const departures = data?.busStopBoard ?? [];
  const coming = new Set(departures.map((departure) => departure.tripId));
  const vehicles = (data?.busVehicles ?? []).filter(
    (vehicle) => vehicle.tripId && coming.has(vehicle.tripId),
  );
  const name = stop ? stopName(stop) : stopId;

  return (
    <SplitPage
      bus
      map={
        <Suspense fallback={null}>
          <BusVehicleMap
            vehicles={vehicles}
            routeShapes={shapes?.busScheduledRouteShapes ?? []}
            stop={stop}
            linkTo={(vehicle) =>
              servicePath("bus", vehicle.tripId ?? "", { stop: stopId, route: vehicle.routeId })
            }
          />
        </Suspense>
      }
    >
      <StopHeader
        key={name}
        mode="bus"
        id={stopId}
        name={name}
        meta={stop ? stopMeta(stop) : "Bus stop"}
      />
      {error ? (
        <RequestError
          error={error}
          title={data ? "Couldn’t refresh. Showing the last board." : "Stop departures unavailable"}
          onRetry={() => retry({ requestPolicy: "network-only" })}
        />
      ) : null}
      <Card title="Departures">
        {departures.map((departure, index) => {
          const time = departure.expectedTime ?? departure.scheduledTime;
          const row = (
            <>
              <span className="bus-route-chip">{departure.routeShortName || "Bus"}</span>
              <span>
                <strong>
                  {departure.headsign || departure.routeLongName || "Destination not reported"}
                </strong>
                <small>
                  {time ? nextDepartureLabel(time, now, false) : "Time not reported"}
                  {departure.scheduledTime && departure.scheduledTime !== time
                    ? ` · scheduled ${tripTime(departure.scheduledTime)}`
                    : ""}
                </small>
              </span>
              <span className="grid justify-items-end gap-1">
                {time ? <time dateTime={time}>{tripTime(time)}</time> : null}
                <DelayPill
                  minutes={departure.delaySeconds == null ? null : departure.delaySeconds / 60}
                />
              </span>
            </>
          );
          const key = `${departure.tripId}-${index}`;
          return departure.tripId ? (
            <Link
              key={key}
              className="go-row"
              to={servicePath("bus", departure.tripId, {
                date: departure.serviceDate,
                stop: stopId,
                route: departure.routeId,
              })}
            >
              {row}
            </Link>
          ) : (
            <div key={key} className="go-row">
              {row}
            </div>
          );
        })}
        {departures.length === 0 ? (
          <Empty className="!min-h-40">
            {data
              ? "No live departures reported for this stop."
              : error
                ? "No board to show."
                : "Loading…"}
          </Empty>
        ) : null}
      </Card>
      <button
        type="button"
        className="btn btn-quiet min-h-11"
        aria-expanded={usual}
        onClick={() => setUsual(!usual)}
      >
        {usual ? "Hide how late buses usually are" : "How late are buses here usually?"}
      </button>
      {usual ? (
        <Suspense fallback={<Empty>Loading…</Empty>}>
          <BusHistoryPanel stopId={stopId} />
        </Suspense>
      ) : null}
      <BusAttribution />
    </SplitPage>
  );
}

export default function Stop() {
  const { mode, id } = useParams();
  if (mode === "bus" && id) return <BusStopPage key={id} stopId={id} />;
  if (mode === "rail" && id) return <RailStop key={id} code={id.toUpperCase()} />;
  return <Empty>This stop link isn’t valid.</Empty>;
}
