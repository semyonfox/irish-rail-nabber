import { useLayoutEffect, useRef, useState } from "react";
import BusTripDetail from "./BusTripDetail";
import TrainDetail from "./TrainDetail";
import { arrivalAdvice, arrivalWindow, days } from "../utils/arriveBy";
import { busEstimate, busStatus, positionLabel, scheduledOnly } from "../utils/tripBus";
import type { BusTrip, TripBus, RailTrip, TripTrain } from "../graphql/trip";
import {
  reportAge,
  nextDayNotice,
  nextDepartureLabel,
  dayLabel,
  heustonNotice,
  shareText,
  departure,
  trainStatus,
  tripBoard,
  tripTime,
} from "../utils/trip";
import { Card, Empty, Icon } from "./ui";

type Section = "headline" | "later" | "earlier" | "cancelled";

function TripTimes({
  service,
  now,
  leaves,
}: {
  service: TripTrain | TripBus;
  now: number;
  leaves: string;
}) {
  const { scheduledDeparture, scheduledArrival, state } = service;
  const bus = "tripId" in service ? service : null;
  const expectedDeparture = bus ? busEstimate(bus, "departure", now) : service.expectedDeparture;
  const cancelled = state === "CANCELLED";
  const estimate = bus ? busEstimate(bus, "arrival", now) : service.expectedArrival;
  const positionDeparture = expectedDeparture && bus?.departureSource === "POSITION";
  const positionArrival = estimate && bus?.arrivalSource === "POSITION";
  const arrives = estimate || scheduledArrival;
  const day = dayLabel(leaves, now);
  const arrivalDay = dayLabel(arrives, now);
  const arrivalLabel = !estimate
    ? "Scheduled arrival"
    : state === "ARRIVED"
      ? "Arrived"
      : !bus
        ? "Irish Rail estimate"
        : bus.arrivalSource === "CARRIED_FORWARD"
          ? "Estimate from an earlier stop"
          : "Expected arrival";
  return (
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
        {positionDeparture && !positionArrival && <p>{positionLabel}</p>}
      </div>
      {!cancelled && (
        <>
          <Icon name="arrow" className="size-5 text-muted" />
          <div>
            <strong>{tripTime(arrives)}</strong>
            <p>
              {positionArrival && !positionDeparture ? positionLabel : arrivalLabel}
              {arrivalDay !== day && ` · ${arrivalDay}`}
            </p>
          </div>
        </>
      )}
      {positionDeparture && positionArrival && <p className="col-span-full">{positionLabel}</p>}
    </div>
  );
}

function Train({
  train,
  to,
  now,
  stale,
  section,
  deadline,
  lastLikely,
}: {
  train: TripTrain;
  to: string;
  now: number;
  stale: boolean;
  section: Section;
  deadline?: string;
  lastLikely: boolean;
}) {
  const { usual } = train;
  const headline = section === "headline";
  const leaves = departure(train, now);
  const day = dayLabel(leaves, now);
  const status = trainStatus(train, stale);
  const range = headline && arrivalWindow(train, now, stale);
  const advice =
    headline || (section === "later" && deadline)
      ? arrivalAdvice(train, deadline, stale, now)
      : null;
  const Heading = headline || section === "cancelled" ? "h2" : "h3";
  return (
    <>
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
      <TripTimes service={train} now={now} leaves={leaves} />
      {range && <p className="font-medium text-ink-2">{range}</p>}
      {advice && (
        <div role="status" aria-atomic="true">
          <div
            className={
              deadline
                ? `tone-block px-3 py-2${lastLikely ? " border-l-4 border-ok" : ""}`
                : "text-muted"
            }
            data-tone={advice.tone}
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
          {advice.warning && <p className="mt-1 text-ink-2">{advice.warning}</p>}
        </div>
      )}
      {train.lastLocation && (
        <p className="flex items-start gap-1.5 text-ink-2">
          <Icon name="pin" className="mt-0.5 size-4 shrink-0" />
          <span>
            {heustonNotice(train, to, now) ?? train.lastLocation}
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
    </>
  );
}

function Bus({
  bus,
  section,
  now,
  stale,
}: {
  bus: TripBus;
  section: Section;
  now: number;
  stale: boolean;
}) {
  const headline = section === "headline";
  const leaves = departure(bus, now);
  const day = dayLabel(leaves, now);
  const scheduled = scheduledOnly(bus, now);
  const status = busStatus(bus, now, stale);
  const Heading = headline || section === "cancelled" ? "h2" : "h3";
  return (
    <>
      <Heading className="flex items-center gap-2 font-semibold">
        <span className="bus-route-chip shrink-0">{bus.routeShortName?.trim() || "Bus"}</span>
        {bus.headsign?.trim() || bus.destination?.trim() || "Destination unavailable"}
      </Heading>
      <div className="flex flex-wrap items-center justify-between gap-2">
        {headline ? (
          <p className="eyebrow">Next bus · {nextDepartureLabel(leaves, now, stale)}</p>
        ) : (
          day !== "Today" && <p className="eyebrow">{day}</p>
        )}
        {status && (
          <p
            className="tone-block px-2.5 py-1 text-sm font-bold"
            data-tone={status.tone}
            role="status"
            aria-atomic="true"
          >
            <span className="sr-only">
              {bus.routeShortName} {day} {tripTime(leaves)}.{" "}
            </span>
            {status.label}
          </p>
        )}
      </div>
      <TripTimes service={bus} now={now} leaves={leaves} />
      {bus.state === "SCHEDULED" && !bus.operatorHasLive && (
        <p className="text-muted">
          {bus.operatorName?.trim() || "This operator"} doesn’t share live times
        </p>
      )}
      {headline && !scheduled && bus.lastSeenAt && (
        <p className="text-muted">Last update {reportAge(bus.lastSeenAt, now)}</p>
      )}
    </>
  );
}

function StopSheet({
  service,
  trip,
  now,
  stale,
  onClose,
}: {
  service: TripBus | TripTrain;
  trip: RailTrip | BusTrip;
  now: number;
  stale: boolean;
  onClose: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const dialog = ref.current;
    dialog?.showModal();
    return () => dialog?.close();
  }, []);
  const route = { from: trip.from.code, to: trip.to.code };
  return (
    <dialog
      ref={ref}
      className="trip-sheet"
      aria-label="Journey stops"
      onCancel={onClose}
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      {"tripId" in service ? (
        <BusTripDetail bus={service} trip={route} now={now} stale={stale} onClose={onClose} />
      ) : (
        <TrainDetail
          trainCode={service.trainCode}
          trainDate={service.trainDate}
          trip={{ ...route, train: service, now }}
          stale={stale}
          onClose={onClose}
        />
      )}
    </dialog>
  );
}

function ShareArrival({ text }: { text: string }) {
  const [result, setResult] = useState("");
  async function share() {
    setResult("");
    try {
      if (navigator.share) await navigator.share({ text });
      else {
        await navigator.clipboard.writeText(text);
        setResult("Copied. Paste it into a message.");
      }
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") return;
      setResult(`Your browser blocked sharing. Copy this instead: ${text}`);
    }
  }
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
      <button type="button" className="btn btn-quiet min-h-11" onClick={() => void share()}>
        Share arrival time
      </button>
      <span className="text-sm text-muted" role="status">
        {result}
      </span>
    </div>
  );
}

function serviceKey(service: TripBus | TripTrain) {
  return "tripId" in service
    ? `${service.tripId}-${service.serviceDate}`
    : `${service.trainCode}-${service.trainDate}`;
}

export default function TripBoard({
  trip,
  failed,
  interrupted = false,
  now,
  deadline,
}: {
  trip: RailTrip | BusTrip;
  failed: boolean;
  interrupted?: boolean;
  now: number;
  deadline?: string;
}) {
  const [selected, setSelected] = useState<TripBus | TripTrain>();
  const { liveUpdatedAt, liveStale } = trip;
  const bus = "buses" in trip;
  const unavailable = !bus && !trip.hasTimetable;
  const updateMissing = liveStale || failed;
  const stale = updateMissing || interrupted;
  const services = bus ? trip.buses : trip.trains;
  const { cancellations, next, later, recent } = tripBoard(services, now);
  const openService =
    selected && services.find((service) => serviceKey(service) === serviceKey(selected));
  if (openService && openService !== selected) setSelected(openService);
  const notice = next && !bus && trip.hasTimetable && nextDayNotice(departure(next, now), now);
  const lastLikely = later.findLast(
    (train) => "trainCode" in train && arrivalAdvice(train, deadline, stale, now)?.veryLikely,
  );
  const row = (service: TripBus | TripTrain, section: Section) => {
    const isBus = "tripId" in service;
    const name = isBus
      ? `bus ${service.routeShortName ?? ""} to ${service.headsign || service.destination || trip.to.name}`
      : `train ${service.trainCode}`;
    return (
      <article
        key={serviceKey(service)}
        className={section === "headline" ? "trip-service headline" : "trip-service"}
      >
        {isBus ? (
          <Bus bus={service} section={section} stale={stale} now={now} />
        ) : (
          <Train
            train={service}
            to={trip.to.code}
            now={now}
            stale={stale}
            section={section}
            deadline={deadline}
            lastLikely={service === lastLikely}
          />
        )}
        <button
          type="button"
          className="trip-open"
          aria-haspopup="dialog"
          aria-label={`View stops for the ${tripTime(service.scheduledDeparture)} ${name}`}
          onClick={(event) => {
            event.currentTarget.focus({ preventScroll: true });
            setSelected(service);
          }}
        >
          View stops <Icon name="arrow" className="size-4" />
        </button>
      </article>
    );
  };

  return (
    <>
      {selected && (
        <StopSheet
          service={selected}
          trip={trip}
          now={now}
          stale={stale}
          onClose={() => setSelected(undefined)}
        />
      )}
      {(updateMissing || unavailable) && (
        <div className="tone-block p-4 text-sm" data-tone="warn" role="status">
          {updateMissing && (
            <p>
              {failed && "Couldn’t refresh departures. "}
              Live times may be out of date.{" "}
              {liveUpdatedAt
                ? `Last updated ${reportAge(liveUpdatedAt, now)}.`
                : "No live update received."}
            </p>
          )}
          {unavailable && (
            <p>Today’s timetable is unavailable. Only trains with live reports are shown.</p>
          )}
        </div>
      )}
      {cancellations.length > 0 && (
        <Card className="divide-y divide-line border-l-4 border-bad">
          {cancellations.map((service) => row(service, "cancelled"))}
        </Card>
      )}
      {notice && <p className="font-semibold text-balance">{notice}</p>}
      {next ? (
        <>
          <Card>{row(next, "headline")}</Card>
          {!stale && <ShareArrival text={shareText(next, trip.to.name, now)} />}
        </>
      ) : (
        <Card>
          <Empty>
            {bus
              ? trip.hasTimetable
                ? "No direct buses found"
                : "No live buses found on this trip right now"
              : unavailable
                ? "No upcoming trains with live reports."
                : !trip.trains.length
                  ? "No direct trains between these stations."
                  : "No further departures listed."}
          </Empty>
        </Card>
      )}
      {later.length > 0 && (
        <Card title={bus ? "Later buses" : "Later trains"}>
          <div className="divide-y divide-line">
            {later.map((service) => row(service, "later"))}
          </div>
        </Card>
      )}
      {bus && !trip.hasTimetable && (
        <p className="text-sm text-muted">Only buses the NTA is reporting are shown.</p>
      )}
      {!bus && recent.length > 0 && (
        <Card title="Earlier trains">
          <div className="divide-y divide-line">
            {recent.map((service) => row(service, "earlier"))}
          </div>
        </Card>
      )}
    </>
  );
}
