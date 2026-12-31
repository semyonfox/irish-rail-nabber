import { Link } from "react-router-dom";
import type { BusConnection, BusTrip, TripBus } from "../graphql/trip";
import { servicePath } from "../utils/paths";
import { busEstimate, changeStatus, positionLabel } from "../utils/tripBus";
import { dayLabel, tripTime } from "../utils/trip";
import { Card } from "./ui";

type Stop = BusTrip["from"];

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
            <p className="change-day">{day}</p>
            <Leg bus={change.first} from={from} to={change.off} stale={status.expired} now={now} />
            <div className="change-point" role="status" aria-atomic="true">
              <h3 className="change-heading">
                <strong>Change at {change.off.name}</strong>
                <span className="tone-block" data-tone={status.tone}>
                  {status.label}
                </span>
              </h3>
              <p>
                {different
                  ? `Walk about ${Math.ceil(change.walkingMetres / 10) * 10} m to ${change.on.name}. `
                  : "Same stop. "}
                Allow {Math.ceil(change.changeSeconds / 60)} min.
              </p>
              <p>{status.reason}</p>
              <p className="text-xs text-muted">{status.source}</p>
            </div>
            <Leg bus={change.second} from={change.on} to={to} stale={status.expired} now={now} />
          </Card>
        );
      })}
      <p className="text-sm text-muted">
        Walking distances are straight-line estimates. The route on foot may be longer.
      </p>
    </section>
  );
}
