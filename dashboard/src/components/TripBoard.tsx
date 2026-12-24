import { arrivalAdvice, arrivalWindow, days } from "../utils/arriveBy";
import type { RailTrip, TripTrain } from "../graphql/trip";
import {
  reportAge,
  nextDayNotice,
  nextDepartureLabel,
  dayLabel,
  departure,
  trainStatus,
  tripBoard,
  tripTime,
} from "../utils/trip";
import { Card, Empty, Icon } from "./ui";

type Section = "headline" | "later" | "earlier" | "cancelled";

function Train({
  train,
  now,
  stale,
  section,
  deadline,
  lastLikely,
}: {
  train: TripTrain;
  now: number;
  stale: boolean;
  section: Section;
  deadline?: string;
  lastLikely: boolean;
}) {
  const { scheduledDeparture, expectedDeparture, scheduledArrival, expectedArrival, state, usual } =
    train;
  const headline = section === "headline";
  const cancelled = state === "CANCELLED";
  const leaves = departure(train);
  const arrives = expectedArrival ?? scheduledArrival;
  const day = dayLabel(leaves, now);
  const arrivalDay = dayLabel(arrives, now);
  const status = trainStatus(train, stale);
  const range = headline && arrivalWindow(train, now, stale);
  const advice = headline || section === "later" ? arrivalAdvice(train, deadline, stale) : null;
  const Heading = headline || section === "cancelled" ? "h2" : "h3";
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
            {day} {tripTime(leaves)}. {status.spoken ?? status.label}
          </span>
          <span aria-hidden="true">{status.label}</span>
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
                    : "Irish Rail estimate"}
                {arrivalDay !== day && ` · ${arrivalDay}`}
              </p>
            </div>
          </>
        )}
      </div>
      {range && <p className="font-medium text-ink-2">{range}</p>}
      {advice && (
        <div
          className={`tone-block px-3 py-2${lastLikely ? " border-l-4 border-ok" : ""}`}
          data-tone={advice.tone}
          role="status"
          aria-atomic="true"
        >
          <p className={advice.count ? "font-bold" : undefined}>
            {lastLikely ? "Last train marked ‘Very likely in time’" : advice.label}
          </p>
          {headline && advice.count && (
            <p>
              {advice.count}
              {advice.historicalOnly && ". This count excludes today’s live times."}
            </p>
          )}
        </div>
      )}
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
      {usual && (section !== "later" || usual.over10 / usual.runs >= 0.25) && (
        <p className="text-muted">
          Over 10 min late on {usual.over10} of its last {usual.runs} {days[usual.dayKind]}
        </p>
      )}
      {!usual && section !== "later" && !(headline && deadline) && (
        <p className="text-muted">Too few recorded arrivals to compare.</p>
      )}
    </article>
  );
}

export default function TripBoard({
  trip,
  failed,
  now,
  deadline,
}: {
  trip: RailTrip;
  failed: boolean;
  now: number;
  deadline?: string;
}) {
  const { trains, liveUpdatedAt, liveStale, hasTimetable } = trip;
  const stale = liveStale || failed;
  const { cancellations, next, later, recent } = tripBoard(trains, now);
  const notice = next && hasTimetable && nextDayNotice(departure(next), now);
  const lastLikely = later.findLast((train) => arrivalAdvice(train, deadline, stale)?.veryLikely);
  const row = (train: TripTrain, section: Section) => (
    <Train
      key={`${train.trainCode}-${train.trainDate}`}
      train={train}
      now={now}
      stale={stale}
      section={section}
      deadline={deadline}
      lastLikely={train === lastLikely}
    />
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
        <Card className="divide-y divide-line border-l-4 border-bad">
          {cancellations.map((train) => row(train, "cancelled"))}
        </Card>
      )}
      {notice && <p className="font-semibold text-balance">{notice}</p>}
      {next ? (
        <Card>{row(next, "headline")}</Card>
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
          <div className="divide-y divide-line">{later.map((train) => row(train, "later"))}</div>
        </Card>
      )}
      {recent.length > 0 && (
        <Card title="Earlier trains">
          <div className="divide-y divide-line">{recent.map((train) => row(train, "earlier"))}</div>
        </Card>
      )}
    </>
  );
}
