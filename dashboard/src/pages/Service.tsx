import { lazy, Suspense, useEffect, useState, type ComponentProps, type ReactNode } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { gql } from "urql";
import BusAttribution from "../components/BusAttribution";
import BusNotices from "../components/BusNotices";
import JourneyStops from "../components/JourneyStops";
import RequestError from "../components/RequestError";
import SplitPage from "../components/SplitPage";
import type { RailStation } from "../components/TrainMap";
import { Card, DelayPill, Empty } from "../components/ui";
import { BUS_SCHEDULED_ROUTE_SHAPES, BUS_STOPS, STATIONS, TRAIN_JOURNEY } from "../graphql/queries";
import { BUS_TRIP_STOPS, type BusTripStops } from "../graphql/trip";
import { useBusPlaces, vehicleAge } from "../utils/busPlaces";
import type { BusRouteShape } from "../utils/busShapes";
import type { BusVehicle } from "../utils/busVehicles";
import { busStops, railStops, type JourneyStop, type Movement } from "../utils/journeyStops";
import { stopPath, type Mode } from "../utils/paths";
import { dublinDay, minutesUntil } from "../utils/trip";
import type { BusStop } from "../utils/useBusStops";
import { useLiveRail } from "../utils/useLiveRail";
import { usePollingQuery } from "../utils/usePollingQuery";

const TrainMap = lazy(() => import("../components/TrainMap"));
const BusVehicleMap = lazy(() => import("../components/BusVehicleMap"));

const BUS_ON_ROUTE = gql`
  query BusOnRoute($routeId: String) {
    busVehicles(routeId: $routeId, limit: 2000) {
      entityId
      vehicleId
      vehicleLabel
      tripId
      shapeId
      routeId
      routeShortName
      routeLongName
      operatorName
      headsign
      latitude
      longitude
      bearing
      speedMetersPerSecond
      currentStopSequence
      stopId
      currentStatus
      occupancyStatus
      sourceTimestamp
      fetchedAt
    }
  }
`;

function useNow() {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 10_000);
    return () => clearInterval(timer);
  }, []);
  return now;
}

function inMinutes(minutes: number) {
  if (minutes <= 0) return "due now";
  return minutes < 60
    ? `in ${minutes} min`
    : `in ${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

function ago(minutes: number) {
  return minutes <= 0 ? "just now" : `${minutes} min ago`;
}

function Answer({
  mode,
  stop,
  away,
  now,
  cancelled,
  passed,
  warning,
}: {
  mode: Mode;
  stop: JourneyStop;
  away: number | null;
  now: number;
  cancelled: boolean;
  passed: boolean;
  warning?: string;
}) {
  const time = stop.time ?? stop.scheduled;
  return (
    <section className="service-card" aria-label="Your stop">
      <p className="service-stop">
        {passed ? `${stop.label === "Expected" ? "Was due at" : stop.label}` : "Reaches"}{" "}
        <Link to={stopPath(mode, stop.code ?? "")}>{stop.name}</Link>
      </p>
      {cancelled || stop.skipped ? (
        <p className="service-answer">
          <strong className="text-bad">{cancelled ? "Cancelled" : "Not stopping here"}</strong>
        </p>
      ) : time ? (
        <p className="service-answer">
          <strong>{time}</strong>
          {passed ? null : <span>{inMinutes(minutesUntil(time, now))}</span>}
          <DelayPill minutes={stop.time ? stop.delay : null} />
        </p>
      ) : null}
      {passed || cancelled ? null : (
        <p>
          {warning ??
            [
              stop.time ? null : "Timetable time, no live time yet",
              away === null ? null : away <= 0 ? "Next stop" : `${away + 1} stops away`,
            ]
              .filter(Boolean)
              .join(" · ")}
        </p>
      )}
    </section>
  );
}

function Stops({ stops, position, ...rest }: ComponentProps<typeof JourneyStops>) {
  const [all, setAll] = useState(false);
  const passed = position ? stops.indexOf(position) : 0;
  return (
    <Card title="Stops">
      <div className="service-stops">
        {passed > 1 ? (
          <button
            type="button"
            className="btn btn-quiet mb-2 ml-2 min-h-11"
            aria-expanded={all}
            onClick={() => setAll(!all)}
          >
            {all ? "Hide earlier stops" : `Show ${passed} earlier stops`}
          </button>
        ) : null}
        <JourneyStops
          {...rest}
          stops={all || passed < 2 ? stops : stops.slice(passed)}
          position={position}
        />
      </div>
    </Card>
  );
}

function ServiceHeader({
  eyebrow,
  title,
  report,
  old,
}: {
  eyebrow: ReactNode;
  title: string;
  report: string;
  old: boolean;
}) {
  useEffect(() => {
    document.title = `${title} · traein`;
    return () => {
      document.title = "traein";
    };
  }, [title]);
  return (
    <header>
      <p className="eyebrow">{eyebrow}</p>
      <h1 className="split-title">{title}</h1>
      <p className="service-report" data-old={old} role="status">
        {report}
      </p>
    </header>
  );
}

function TrainService({
  code,
  date,
  stop,
  to,
}: {
  code: string;
  date?: string;
  stop?: string;
  to?: string;
}) {
  const now = useNow();
  const navigate = useNavigate();
  const [{ data: live }] = useLiveRail();
  const [{ data: stationData }] = usePollingQuery<{ stations: RailStation[] }>({
    query: STATIONS,
  });
  const train = live?.liveTrains.find((item) => item.trainCode === code);
  const trainDate = date ?? train?.trainDate ?? null;
  const [{ data, error }, retry] = usePollingQuery<{ trainJourney: Movement[] }>({
    query: TRAIN_JOURNEY,
    variables: { trainCode: code, trainDate },
    pollInterval: 15_000,
  });
  const movements = [...(data?.trainJourney ?? [])].sort(
    (left, right) => left.locationOrder - right.locationOrder,
  );
  const rows = railStops(movements, stop);
  const position = rows.findLast((row) => row.label !== "Expected");
  const mine = rows.find((row) => row.code === stop);
  const passed = Boolean(mine && position && mine.sequence <= position.sequence);
  const age = position?.time ? -minutesUntil(position.time, now) : null;
  const finished = position !== undefined && position === rows.at(-1);
  const parkWest = position?.code === "PWESF" || position?.code === "CHORC";
  const located = train?.latitude != null && train.longitude != null;
  const [first] = movements;

  return (
    <SplitPage
      map={
        <Suspense fallback={null}>
          <TrainMap
            trains={train ? [train] : []}
            stations={stationData?.stations ?? []}
            selectedTrainCode={code}
            selectedTrainDate={trainDate}
            selectedStationCode={stop}
            onStationClick={(station) => void navigate(stopPath("rail", station.stationCode))}
          />
        </Suspense>
      }
    >
      <ServiceHeader
        eyebrow={`Train ${code}`}
        title={
          first?.trainOrigin && first.trainDestination
            ? `${first.trainOrigin} to ${first.trainDestination}`
            : `Train ${code}`
        }
        report={
          position
            ? `${position.label} ${position.name}${age === null ? "" : `, ${ago(age)}`}${located || finished ? "" : ". It isn’t on the map"}`
            : data
              ? "This train hasn’t reported yet"
              : "Checking the last report…"
        }
        old={!finished && age !== null && age > 15}
      />
      {error ? (
        <RequestError
          error={error}
          title={data ? "Couldn’t refresh. Showing the last report." : "Train unavailable"}
          onRetry={() => retry({ requestPolicy: "network-only" })}
        />
      ) : null}
      {mine ? (
        <Answer
          mode="rail"
          stop={mine}
          passed={passed}
          cancelled={false}
          now={now}
          away={position ? rows.indexOf(mine) - rows.indexOf(position) - 1 : null}
          warning={
            stop === "HSTON" && parkWest && mine.time && minutesUntil(mine.time, now) < 0
              ? "Last reported at Park West. Arrival at Heuston unconfirmed."
              : undefined
          }
        />
      ) : null}
      {rows.length > 0 ? (
        <Stops stops={rows} mine={stop} to={to} position={position} stale={Boolean(error)} />
      ) : data ? (
        <Empty>No stops have been recorded for this train.</Empty>
      ) : error ? null : (
        <Empty>Loading stops…</Empty>
      )}
    </SplitPage>
  );
}

function BusService({
  tripId,
  date,
  stop,
  to,
  route,
}: {
  tripId: string;
  date?: string;
  stop?: string;
  to?: string;
  route?: string;
}) {
  const now = useNow();
  const [days] = useState(() => {
    if (date) return [date];
    const today = dublinDay(Date.now());
    const yesterday = dublinDay(Date.now() - 86_400_000);
    return minutesUntil("04:00", Date.now()) > 0 && minutesUntil("04:00", Date.now()) <= 240
      ? [yesterday, today]
      : [today, yesterday];
  });
  const [day, setDay] = useState(0);
  const [{ data, error, fetching }, retry] = usePollingQuery<{ busTripStops: BusTripStops | null }>(
    {
      query: BUS_TRIP_STOPS,
      variables: { tripId, serviceDate: days[day], to },
      requestPolicy: "cache-and-network",
      pollInterval: 30_000,
    },
  );
  const missing = data?.busTripStops === null && !fetching;
  if (missing && day + 1 < days.length) setDay(day + 1);
  const journey = data?.busTripStops ?? undefined;

  const [{ data: vehicleData }] = usePollingQuery<{ busVehicles: BusVehicle[] }>({
    query: BUS_ON_ROUTE,
    variables: { routeId: route },
    pollInterval: 15_000,
  });
  const vehicle = vehicleData?.busVehicles.find((item) => item.tripId === tripId);
  const place = useBusPlaces(!vehicle);
  const routeId = vehicle?.routeId ?? route ?? null;
  const shapeStop = stop ?? journey?.stops[0]?.stopId;
  const [{ data: shapeData }] = usePollingQuery<{ busScheduledRouteShapes: BusRouteShape[] }>({
    query: BUS_SCHEDULED_ROUTE_SHAPES,
    variables: { stopId: shapeStop, limit: 24 },
    pause: !shapeStop,
  });
  const ownShapes = (shapeData?.busScheduledRouteShapes ?? []).filter((shape) =>
    vehicle?.shapeId ? shape.shapeId === vehicle.shapeId : shape.routeId === routeId,
  );
  const [{ data: stopData }] = usePollingQuery<{ busStops: BusStop[] }>({
    query: BUS_STOPS,
    variables: { search: stop, limit: 5 },
    pause: !stop,
  });

  const stale = Boolean(journey?.liveStale || error);
  const list = journey && busStops(journey, now, stale);
  const mine = list?.stops.find((row) => row.code === stop);
  const mineRaw = journey?.stops.find((item) => item.stopId === stop);
  const passed = Boolean(
    mineRaw && Date.parse(mineRaw.expected ?? mineRaw.scheduled) + 60_000 < now,
  );
  const cancelled = journey?.state === "CANCELLED";
  const seen = vehicle && place(vehicle, now);
  const age = vehicle && vehicleAge(vehicle, now);
  const report = cancelled
    ? "This bus is cancelled"
    : seen && age !== undefined
      ? seen.label.includes("seen")
        ? seen.label
        : `${seen.label}, ${ago(age)}`
      : !journey
        ? "Checking the last report…"
        : journey.state === "LIVE"
          ? "No position from this bus. Times are NTA predictions"
          : journey.operatorHasLive
            ? "Timetable only. This bus hasn’t reported yet"
            : `Timetable only. ${journey.operatorName ?? "This company"} doesn’t share live times`;
  const headsign = journey?.headsign || vehicle?.headsign;
  const title = headsign ? `To ${headsign}` : "Bus";
  const fleet = vehicle?.vehicleLabel || vehicle?.vehicleId;

  return (
    <SplitPage
      bus
      map={
        <Suspense fallback={null}>
          <BusVehicleMap
            vehicles={vehicle ? [vehicle] : []}
            selected={vehicle}
            routeShapes={ownShapes}
            stop={stopData?.busStops.find((item) => item.stopId === stop)}
          />
        </Suspense>
      }
    >
      <ServiceHeader
        eyebrow={
          <>
            <span className="bus-route-chip">
              {journey?.routeShortName || vehicle?.routeShortName || "Bus"}
            </span>{" "}
            {journey?.operatorName ?? vehicle?.operatorName}
          </>
        }
        title={title}
        report={missing ? "This bus isn’t in the current timetable" : report}
        old={age !== undefined && age > 4}
      />
      {error ? (
        <RequestError
          error={error}
          title={journey ? "Couldn’t refresh. Showing the last times." : "Bus stops unavailable"}
          onRetry={() => retry({ requestPolicy: "network-only" })}
        />
      ) : null}
      {mine && list ? (
        <Answer
          mode="bus"
          stop={mine}
          passed={passed}
          cancelled={cancelled}
          now={now}
          away={list.next ? list.stops.indexOf(mine) - list.stops.indexOf(list.next) : null}
          warning={stale ? "Live times may be out of date." : undefined}
        />
      ) : null}
      <BusNotices routeIds={[routeId]} />
      {list?.stops.length ? (
        <Stops bus stops={list.stops} mine={stop} to={to} position={list.next} stale={stale} />
      ) : missing && day + 1 === days.length ? (
        <Empty>No stops found for this bus.</Empty>
      ) : error ? null : (
        <Empty>Loading stops…</Empty>
      )}
      {fleet ? (
        <p className="text-xs text-muted">Bus {fleet}, if you left something on it.</p>
      ) : null}
      <BusAttribution />
    </SplitPage>
  );
}

export default function Service() {
  const { mode, id } = useParams();
  const [params] = useSearchParams();
  const date = params.get("date") ?? undefined;
  const stop = params.get("stop") ?? undefined;
  const to = params.get("to") ?? undefined;
  if (mode === "rail" && id)
    return <TrainService key={id} code={id.toUpperCase()} date={date} stop={stop} to={to} />;
  if (mode === "bus" && id)
    return (
      <BusService
        key={`${id}${date}`}
        tripId={id}
        date={date}
        stop={stop}
        to={to}
        route={params.get("route") ?? undefined}
      />
    );
  return <Empty>This link isn’t valid.</Empty>;
}
