import { useEffect, useState } from "react";
import type { RailTrip, TripTrain } from "../graphql/trip";
import {
  reportAge,
  nextDepartureLabel,
  dayLabel,
  departure,
  trainStatus,
  tripBoard,
  tripTime,
} from "../utils/trip";
import { Card, Empty, Icon } from "./ui";

const days = { WEEKDAY: "weekdays", SATURDAY: "Saturdays", SUNDAY: "Sundays" };

function Train({
  train,
  now,
  stale,
  headline = false,
}: {
  train: TripTrain;
  now: number;
  stale: boolean;
  headline?: boolean;
}) {
  const { scheduledDeparture, expectedDeparture, scheduledArrival, expectedArrival, state, usual } =
    train;
  const cancelled = state === "CANCELLED";
  const leaves = departure(train);
  const arrives = expectedArrival ?? scheduledArrival;
  const day = dayLabel(leaves, now);
  const arrivalDay = dayLabel(arrives, now);
  const status = trainStatus(train, stale);
  const Heading = headline || cancelled ? "h2" : "h3";
  return (
    <article className={headline ? "trip-train headline" : "trip-train"}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Heading className="eyebrow">
          {headline ? `Next train · ${nextDepartureLabel(leaves, now, stale)}` : train.trainCode}
          {!headline && day !== "Today" && ` · ${day}`}
        </Heading>
        <span
          className="tone-block px-2.5 py-1 text-sm font-bold"
          data-tone={status.tone}
          role="status"
          aria-atomic="true"
        >
          <span className="sr-only">
            {day} {tripTime(leaves)}.{" "}
          </span>
          <span>{status.label}</span>
        </span>
      </div>
      <div className="trip-times">
        <div>
          <strong>{tripTime(leaves)}</strong>
          <p>
            {cancelled || !expectedDeparture
              ? "Scheduled departure"
              : state === "DEPARTED" || state === "ARRIVED"
                ? "Left"
                : leaves !== scheduledDeparture
                  ? `Scheduled ${tripTime(scheduledDeparture)}`
                  : "Departs"}
          </p>
        </div>
        {!cancelled && (
          <>
            <Icon name="arrow" className="size-5 text-muted" />
            <div>
              <strong>{tripTime(arrives)}</strong>
              <p>
                {!expectedArrival
                  ? "Scheduled arrival"
                  : state === "ARRIVED"
                    ? "Arrived"
                    : "Expected arrival"}
                {arrivalDay !== day && ` · ${arrivalDay}`}
              </p>
            </div>
          </>
        )}
      </div>
      {train.lastLocation && (
        <p className="flex items-start gap-1.5 text-ink-2">
          <Icon name="pin" className="mt-0.5 size-4 shrink-0" />
          <span>
            {train.lastLocation}
            {train.lastSeenAt && (
              <span className="text-muted"> · {reportAge(train.lastSeenAt, now)}</span>
            )}
          </span>
        </p>
      )}
      <p className="text-muted">
        {usual
          ? `Over 10 min late on ${usual.over10} of its last ${usual.runs} ${days[usual.dayKind]}`
          : "Too few recorded arrivals to compare."}
      </p>
    </article>
  );
}

export default function TripBoard({ trip, failed }: { trip: RailTrip; failed: boolean }) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 10_000);
    return () => clearInterval(timer);
  }, []);
  const { trains, liveUpdatedAt, liveStale, hasTimetable } = trip;
  const stale = liveStale || failed;
  const { cancellations, next, later, recent } = tripBoard(trains, now);
  const tomorrow = next && dayLabel(departure(next), now) === "Tomorrow";
  const row = (train: TripTrain) => (
    <Train key={`${train.trainCode}-${train.trainDate}`} train={train} now={now} stale={stale} />
  );

  return (
    <>
      {(stale || !hasTimetable) && (
        <div className="tone-block p-4 text-sm" data-tone="warn" role="status">
          {stale && (
            <p>
              {failed && "Couldn’t refresh departures. "}
              Live times may be out of date.{" "}
              {liveUpdatedAt
                ? `Last updated ${reportAge(liveUpdatedAt, now)}.`
                : "No live update received."}
            </p>
          )}
          {!hasTimetable && (
            <p>Today’s timetable is unavailable. Only trains with live reports are shown.</p>
          )}
        </div>
      )}
      {cancellations.length > 0 && (
        <Card className="divide-y divide-line border-l-4 border-bad">{cancellations.map(row)}</Card>
      )}
      {tomorrow && hasTimetable && (
        <p className="font-semibold">No more trains today. The next one runs tomorrow.</p>
      )}
      {next ? (
        <Card>
          <Train train={next} now={now} stale={stale} headline />
        </Card>
      ) : (
        <Card>
          <Empty>
            {!hasTimetable
              ? "No upcoming trains with live reports."
              : !trains.length
                ? "No direct trains between these stations."
                : "No further departures listed."}
          </Empty>
        </Card>
      )}
      {later.length > 0 && (
        <Card title="Later trains">
          <div className="divide-y divide-line">{later.map(row)}</div>
        </Card>
      )}
      {recent.length > 0 && (
        <Card title="Earlier trains">
          <div className="divide-y divide-line">{recent.map(row)}</div>
        </Card>
      )}
    </>
  );
}
