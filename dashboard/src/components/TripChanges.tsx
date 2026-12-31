import { Link } from "react-router-dom";
import type { BusConnection, BusTrip, TripBus } from "../graphql/trip";
import { servicePath } from "../utils/paths";
import { busEstimate, positionLabel } from "../utils/tripBus";
import { dayLabel, tripTime } from "../utils/trip";
import { Card } from "./ui";

type Stop = BusTrip["from"];

const UNKNOWN = "By the timetable. Live times are missing or out of date.";

function changeStatus(change: BusConnection, now: number, stale: boolean) {
  const old = [change.first, change.second].some((bus) => {
    const age = bus.lastSeenAt ? now - Date.parse(bus.lastSeenAt) : Infinity;
    return age >= 4 * 60_000;
  });
  if (stale || old) return { label: "Not known", tone: "neutral", reason: UNKNOWN };
  const states = {
    FINE: { label: "Fine", tone: "ok" },
    TIGHT: { label: "Tight", tone: "warn" },
    MISSED: { label: "Missed", tone: "bad" },
    NOT_KNOWN: { label: "Not known", tone: "neutral" },
  };
  const minutes = Math.floor(change.spareSeconds / 60);
  const spare = (change.state === "FINE" || change.state === "TIGHT") && minutes >= 0;
  return {
    ...states[change.state],
    reason: spare
      ? `${minutes ? `About ${minutes}` : "Under 1"} min to spare, by the times shown.`
      : change.reason,
  };
}

function legSource(bus: TripBus, departs: string | null, arrives: string | null) {
  if (!departs && !arrives) return "By the timetable";
  const sources = [departs && bus.departureSource, arrives && bus.arrivalSource];
  if (sources.includes("CARRIED_FORWARD")) return "Estimate from an earlier stop";
  if (sources.includes("POSITION")) return positionLabel;
  return departs && arrives ? "Live times" : "Part live, part timetable";
}

function Leg({
  bus,
  from,
  to,
  stale,
  now,
}: {
  bus: TripBus;
  from: Stop;
  to: Stop;
  stale: boolean;
  now: number;
}) {
  const departs = stale ? null : busEstimate(bus, "departure", now);
  const arrives = stale ? null : busEstimate(bus, "arrival", now);
  const departure = departs ?? bus.scheduledDeparture;
  const arrival = arrives ?? bus.scheduledArrival;
  return (
    <div className="change-leg">
      <div className="change-leg-route">
        <span className="bus-route-chip">{bus.routeShortName || "Bus"}</span>
        <strong>{bus.headsign || bus.destination || to.name}</strong>
      </div>
      <div className="change-leg-stops">
        <p>
          <time dateTime={departure}>{tripTime(departure)}</time>
          <span>{from.name}</span>
        </p>
        <p>
          <time dateTime={arrival}>{tripTime(arrival)}</time>
          <span>{to.name}</span>
        </p>
      </div>
      <div className="change-leg-meta">
        <span>{legSource(bus, departs, arrives)}</span>
        <Link
          to={servicePath("bus", bus.tripId, {
            date: bus.serviceDate,
            stop: from.code,
            to: to.code,
          })}
        >
          Follow this bus
        </Link>
      </div>
    </div>
  );
}

export default function TripChanges({
  changes,
  from,
  to,
  stale,
  now,
}: {
  changes: BusConnection[];
  from: Stop;
  to: Stop;
  stale: boolean;
  now: number;
}) {
  if (!changes.length) return null;
  return (
    <section className="trip-changes" aria-label="Trips with one change">
      <h2 className="eyebrow">With one change</h2>
      {changes.map((change) => {
        const status = changeStatus(change, now, stale);
        const day = dayLabel(change.first.scheduledDeparture, now);
        const different = change.off.code !== change.on.code;
        return (
          <Card
            key={`${change.first.tripId}-${change.first.serviceDate}-${change.second.tripId}-${change.second.serviceDate}`}
            className="change-card"
          >
            <header className="change-heading">
              <p>
                {day}
                <span> · one change</span>
              </p>
              <span className="tone-block" data-tone={status.tone}>
                {status.label}
              </span>
            </header>
            <Leg bus={change.first} from={from} to={change.off} stale={stale} now={now} />
            <div className="change-point">
              <strong>Change at {change.off.name}</strong>
              <p>
                {different
                  ? `Walk about ${Math.ceil(change.walkingMetres / 10) * 10} m to ${change.on.name}. `
                  : "Same stop. "}
                Allow {Math.ceil(change.changeSeconds / 60)} min.
              </p>
              <p role="status">{status.reason}</p>
            </div>
            <Leg bus={change.second} from={change.on} to={to} stale={stale} now={now} />
          </Card>
        );
      })}
      <p className="text-sm text-muted">
        Walking distances are straight-line estimates. The route on foot may be longer.
      </p>
    </section>
  );
}
