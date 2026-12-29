import { useEffect, useState, type ComponentProps, type ReactNode } from "react";
import { Link, useOutletContext, useParams, useSearchParams } from "react-router-dom";
import BusAttribution from "../components/BusAttribution";
import BusNotices from "../components/BusNotices";
import JourneyStops from "../components/JourneyStops";
import RequestError from "../components/RequestError";
import { DelayPill, Empty, Icon } from "../components/ui";
import { BUS_TRIP_STOPS, type BusTripStops } from "../graphql/trip";
import { useBusPlaces, vehicleAge } from "../utils/busPlaces";
import { busStops, railStops, type JourneyStop } from "../utils/journeyStops";
import { stopPath, type Mode } from "../utils/paths";
import { dublinDay, minutesToStop, minutesUntil, wholeMinutes } from "../utils/trip";
import { usePollingQuery } from "../utils/usePollingQuery";
import type { LiveMapData } from "./Live";

function useNow() {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 10_000);
    return () => clearInterval(timer);
  }, []);
  return now;
}

const OLD_MINUTES = 15;

function duration(minutes: number) {
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return [hours && `${hours} h`, (rest || !hours) && `${rest} min`].filter(Boolean).join(" ");
}

function certain(possible: number[]) {
  return possible.length === 1 ? possible[0] : null;
}

function longPast(possible: number[]) {
  return possible.length > 0 && Math.max(...possible) < -OLD_MINUTES;
}

function inMinutes(minutes: number) {
  return minutes <= 0 ? "due now" : `in ${duration(minutes)}`;
}

function ago(minutes: number) {
  return minutes <= 0 ? "just now" : `${duration(minutes)} ago`;
}

function Answer({
  mode,
  stop,
  away,
  possible,
  cancelled,
  passed,
  warning,
}: {
  mode: Mode;
  stop: JourneyStop;
  away: number | null;
  possible: number[];
  cancelled: boolean;
  passed: boolean;
  warning?: string;
}) {
  const time = stop.time ?? stop.scheduled;
  const minutes = certain(possible);
  const overdue = !passed && longPast(possible);
  return (
    <section className="service-card" aria-label="Your stop">
      <p className="service-stop">
        {overdue || (passed && stop.label === "Expected")
          ? "Was due at"
          : passed
            ? stop.label
            : "Reaches"}{" "}
        <Link to={stopPath(mode, stop.code ?? "")}>{stop.name}</Link>
      </p>
      {cancelled || stop.skipped ? (
        <p className="service-answer">
          <strong className="text-bad">{cancelled ? "Cancelled" : "Not stopping here"}</strong>
        </p>
      ) : time ? (
        <p className="service-answer">
          <strong>{time}</strong>
          {passed || minutes === null ? null : (
            <span>{overdue ? ago(-minutes) : inMinutes(minutes)}</span>
          )}
          {overdue ? null : <DelayPill minutes={stop.time ? stop.delay : null} />}
        </p>
      ) : null}
      {passed || cancelled ? null : (
        <p>
          {warning ??
            (overdue ? "No report from this stop" : null) ??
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

function Stops({ stops, position, mine, to, bus, stale }: ComponentProps<typeof JourneyStops>) {
  const [all, setAll] = useState(false);
  // a train's position is where it last reported, a bus's is where it's due next
  const next = bus ? position : stops[position ? stops.indexOf(position) + 1 : 0];
  const main = stops.filter(
    (stop, index) =>
      stop === position ||
      stop === next ||
      index === stops.length - 1 ||
      (stop.code !== null && (stop.code === mine || stop.code === to)),
  );
  return (
    <section aria-label="Stops">
      <JourneyStops
        stops={all ? stops : main}
        all={stops}
        position={position}
        mine={mine}
        to={to}
        bus={bus}
        stale={stale}
      />
      {main.length < stops.length ? (
        <button
          type="button"
          className="pocket-more"
          aria-expanded={all}
          onClick={() => setAll(!all)}
        >
          {all ? "Show fewer" : `Show all ${stops.length} stops`}
          <Icon name={all ? "sortUp" : "sortDown"} />
        </button>
      ) : null}
    </section>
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
      <h1 className="pocket-title">{title}</h1>
      <p className="service-report" data-old={old} role="status">
        {report}
      </p>
    </header>
  );
}

function TrainService({ code, stop, to }: { code: string; stop?: string; to?: string }) {
  const now = useNow();
  const { trains, journey, journeyNotice } = useOutletContext<LiveMapData>();
  const train = trains.find((item) => item.trainCode === code);
  const { stops, error, late } = journey;
  const movements = [...(stops ?? [])].sort(
    (left, right) => left.locationOrder - right.locationOrder,
  );
  const rows = railStops(movements, stop);
  const position = rows.findLast((row) => row.label !== "Expected");
  const mine = rows.find((row) => row.code === stop);
  const passed = Boolean(mine && position && mine.sequence <= position.sequence);
  const [first] = movements;
  const origin = movements.find((row) => row.locationType === "O")?.scheduledDeparture;
  const until = (row: JourneyStop | undefined) =>
    row ? minutesToStop(row, first?.trainDate, origin?.slice(0, 5), now) : [];
  const reported = until(position);
  const since = certain(reported);
  const when =
    since !== null
      ? `, ${ago(-since)}`
      : position?.time && longPast(reported)
        ? ` at ${position.time}`
        : "";
  const possible = until(mine);
  const minutes = certain(possible);
  const finished = position !== undefined && position === rows.at(-1);
  const parkWest = position?.code === "PWESF" || position?.code === "CHORC";
  const located = train?.latitude != null && train.longitude != null;

  return (
    <>
      <ServiceHeader
        eyebrow={`Train ${code}`}
        title={
          first?.trainOrigin && first.trainDestination
            ? `${first.trainOrigin} to ${first.trainDestination}`
            : `Train ${code}`
        }
        report={
          position
            ? `${position.label} ${position.name}${when}${located || finished ? "" : ". It isn’t on the map"}`
            : stops
              ? "This train hasn’t reported yet"
              : "Checking the last report…"
        }
        old={!finished && longPast(reported)}
      />
      {journeyNotice}
      {mine ? (
        <Answer
          mode="rail"
          stop={mine}
          passed={passed}
          cancelled={false}
          possible={possible}
          away={position ? rows.indexOf(mine) - rows.indexOf(position) - 1 : null}
          warning={
            stop === "HSTON" && parkWest && mine.time && minutes !== null && minutes < 0
              ? "Last reported at Park West. Arrival at Heuston unconfirmed."
              : undefined
          }
        />
      ) : null}
      {rows.length > 0 ? (
        <Stops
          stops={rows}
          mine={stop}
          to={to}
          position={position}
          stale={late || Boolean(error)}
        />
      ) : stops ? (
        <Empty>No stops have been recorded for this train.</Empty>
      ) : error ? null : (
        <Empty>Loading stops…</Empty>
      )}
    </>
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
    const today = dublinDay(now);
    const yesterday = new Date(Date.parse(today) - 86_400_000).toISOString().slice(0, 10);
    const untilFour = minutesUntil("04:00", now);
    return untilFour > 0 && untilFour <= 240 ? [yesterday, today] : [today, yesterday];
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

  const { vehicles } = useOutletContext<LiveMapData>();
  const vehicle = vehicles.find((item) => item.tripId === tripId);
  const place = useBusPlaces(!vehicle);
  const routeId = vehicle?.routeId ?? route ?? null;
  const stale = Boolean(journey?.liveStale || error);
  const list = journey && busStops(journey, now, stale);
  const mine = list?.stops.find((row) => row.code === stop);
  const mineRaw = journey?.stops.find((item) => item.stopId === stop);
  const passed = Boolean(
    mineRaw && Date.parse(mineRaw.expected ?? mineRaw.scheduled) + 60_000 < now,
  );
  const due = (mine?.time && mineRaw?.expected) || mineRaw?.scheduled;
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
    <>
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
          possible={due ? [wholeMinutes(Date.parse(due)) - wholeMinutes(now)] : []}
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
    </>
  );
}

export default function Service() {
  const { mode, id } = useParams();
  const [params] = useSearchParams();
  const date = params.get("date") ?? undefined;
  const stop = params.get("stop") ?? undefined;
  const to = params.get("to") ?? undefined;
  if (mode === "rail" && id)
    return <TrainService key={id} code={id.toUpperCase()} stop={stop} to={to} />;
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
