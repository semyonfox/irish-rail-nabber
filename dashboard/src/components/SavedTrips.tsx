import { Link } from "react-router-dom";
import { BUS_TRIP, RAIL_TRIP, type BusTrip, type RailTrip } from "../graphql/trip";
import { savedParams, type SavedTrip } from "../utils/savedTrips";
import {
  defaultDirection,
  departure,
  nextDepartureLabel,
  trainStatus,
  tripBoard,
  tripTime,
} from "../utils/trip";
import { busStatus } from "../utils/tripBus";
import { usePollingQuery } from "../utils/usePollingQuery";
import { Card } from "./ui";

function SavedTripRow({ trip, trips, now }: { trip: SavedTrip; trips: SavedTrip[]; now: number }) {
  const bus = trip.mode === "bus";
  const way = bus ? trip : defaultDirection(trip, now);
  const [{ data, error }] = usePollingQuery<{ railTrip: RailTrip } | { busTrip: BusTrip }>({
    query: bus ? BUS_TRIP : RAIL_TRIP,
    variables: { from: way.from, to: way.to },
    pollInterval: 30_000,
    requestPolicy: "cache-and-network",
  });
  const board = data && ("busTrip" in data ? data.busTrip : data.railTrip);
  const stale = Boolean(error || board?.liveStale);
  const services = board && ("buses" in board ? board.buses : board.trains);
  const next = services && tripBoard(services, now).next;
  const status =
    next && ("tripId" in next ? busStatus(next, now, stale) : trainStatus(next, stale));
  const leaves = next && departure(next, now);
  const from = bus ? trip.fromName : (board?.from.name ?? way.from);
  const to = bus ? trip.toName : (board?.to.name ?? way.to);
  return (
    <Link className="go-row" to={`/trip?${savedParams(way, trips).toString()}`}>
      <time dateTime={leaves}>{leaves ? tripTime(leaves) : "--:--"}</time>
      <span>
        <strong>
          {from} to {to}
        </strong>
        <small>
          {leaves
            ? nextDepartureLabel(leaves, now, stale)
            : board
              ? "Nothing listed right now"
              : error
                ? "Couldn’t check this trip"
                : "Checking the next one…"}
        </small>
      </span>
      {status ? (
        <span className="tone-block px-2 py-0.5 text-[13px] font-semibold" data-tone={status.tone}>
          {status.label}
        </span>
      ) : null}
    </Link>
  );
}

export default function SavedTrips({ trips, now }: { trips: SavedTrip[]; now: number }) {
  if (trips.length === 0) return null;
  return (
    <Card title="Your trips">
      {trips.map((trip) => (
        <SavedTripRow
          key={`${trip.mode}-${trip.from}-${trip.to}`}
          trip={trip}
          trips={trips}
          now={now}
        />
      ))}
    </Card>
  );
}
