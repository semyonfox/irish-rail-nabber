import { BUS_TRIP_STOPS, type BusTripStops, type TripBus } from "../graphql/trip";
import { busStops } from "../utils/journeyStops";
import type { Trip } from "../utils/trip";
import { usePollingQuery } from "../utils/usePollingQuery";
import JourneyStops from "./JourneyStops";
import RequestError from "./RequestError";
import { Empty, Sheet } from "./ui";

export default function BusTripDetail({
  bus,
  trip,
  now,
  stale,
  onClose,
}: {
  bus: TripBus;
  trip: Trip;
  now: number;
  stale: boolean;
  onClose: () => void;
}) {
  const [{ data, fetching, error }, retry] = usePollingQuery<{ busTripStops: BusTripStops | null }>(
    {
      query: BUS_TRIP_STOPS,
      variables: { tripId: bus.tripId, serviceDate: bus.serviceDate, to: trip.to },
      requestPolicy: "network-only",
      pollInterval: 30_000,
    },
  );
  const journey = data?.busTripStops;
  const service = journey ?? bus;
  const outdated = stale || Boolean(journey?.liveStale || error);
  const list = journey && busStops(journey, now, outdated);
  const next = list?.next;
  return (
    <Sheet
      label="bus details"
      onClose={onClose}
      eyebrow={
        <>
          <span className="bus-route-chip">{service.routeShortName || "Bus"}</span>
          {service.operatorName}
        </>
      }
      title={service.headsign || bus.destination || "Bus stops"}
      subtitle={
        <>
          {service.state === "CANCELLED" ? (
            <p className="font-bold text-bad">Cancelled</p>
          ) : service.state === "SCHEDULED" ? (
            <p>
              Timetable only
              {!service.operatorHasLive &&
                ` · ${service.operatorName || "This operator"} doesn’t share live times`}
            </p>
          ) : (
            journey && (
              <p>
                {journey.stops.some((stop) => stop.source === "POSITION")
                  ? "Estimates use NTA forecasts or the bus’s position."
                  : "Expected times are NTA predictions."}
              </p>
            )
          )}
          {outdated && journey && <p role="status">Live times may be out of date.</p>}
          {next && (
            <p className="mt-1 font-semibold">
              Next estimate · {next.name} at {next.time}
            </p>
          )}
        </>
      }
    >
      {fetching && !data && <Empty>Loading stops…</Empty>}
      {error && (
        <RequestError
          bare
          error={error}
          title="Bus stops unavailable"
          onRetry={() => retry({ requestPolicy: "network-only" })}
        />
      )}
      {list?.stops.length ? (
        <JourneyStops bus stops={list.stops} trip={trip} position={next} stale={outdated} />
      ) : (
        !fetching && !error && <Empty>No stops found for this bus on this date.</Empty>
      )}
    </Sheet>
  );
}
