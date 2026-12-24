import { startTransition, useEffect, useState } from "react";
import { Navigate, useSearchParams } from "react-router-dom";
import RequestError from "../components/RequestError";
import TripBoard from "../components/TripBoard";
import TripPicker, { type Station } from "../components/TripPicker";
import { Empty, Icon, PageHeader } from "../components/ui";
import { RAIL_TRIP, type RailTrip } from "../graphql/trip";
import { STATIONS } from "../graphql/queries";
import {
  readTrips,
  writeTrips,
  savedParams,
  tripParams,
  type SavedTrip,
} from "../utils/savedTrips";
import {
  arrivalDeadline,
  dayLabel,
  defaultDirection,
  reverse,
  validTime,
  type Trip,
} from "../utils/trip";
import { usePollingQuery } from "../utils/usePollingQuery";
import "./trip.css";

function samePair(a: Trip, b: Trip) {
  return (a.from === b.from && a.to === b.to) || (a.from === b.to && a.to === b.from);
}

export default function MyTrip({
  swapThisVisit,
  setSwapThisVisit,
}: {
  swapThisVisit?: Trip;
  setSwapThisVisit: (trip?: Trip) => void;
}) {
  const [params, setParams] = useSearchParams();
  const [saved, setSaved] = useState(readTrips);
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 10_000);
    return () => clearInterval(timer);
  }, []);
  const [field, setField] = useState<keyof Trip | null>(null);
  const trip = {
    from: params.get("from")?.trim().toUpperCase() ?? "",
    to: params.get("to")?.trim().toUpperCase() ?? "",
  };
  const complete = Boolean(trip.from && trip.to && trip.from !== trip.to);
  const param = params.get("arriveBy");
  const time = validTime(param) ? param : "";
  const deadline = arrivalDeadline(time, now);
  const deadlineDay = deadline && dayLabel(deadline, now);
  const [{ data, error, operation }, retry] = usePollingQuery<
    { railTrip: RailTrip },
    Trip & { arriveBy?: string }
  >({
    query: RAIL_TRIP,
    variables: { ...trip, arriveBy: deadline },
    pause: !complete,
    requestPolicy: "network-only",
    pollInterval: 30_000,
  });
  const [last, setLast] = useState<{ board: RailTrip; deadline?: string }>();
  if (data?.railTrip && data.railTrip !== last?.board) {
    setLast({ board: data.railTrip, deadline: operation?.variables.arriveBy });
  }
  const board =
    last?.board.from.code === trip.from &&
    last.board.to.code === trip.to &&
    last.deadline === deadline
      ? last.board
      : undefined;
  const tripError =
    operation?.variables.from === trip.from &&
    operation.variables.to === trip.to &&
    operation.variables.arriveBy === deadline
      ? error
      : undefined;
  const current = saved.find((item) => samePair(item, trip));
  const [saveError, setSaveError] = useState(false);
  const [{ data: stations, error: stationError }, retryStations] = usePollingQuery<{
    stations: Station[];
  }>({
    query: STATIONS,
    pause: complete && !field && !saved.length,
  });
  const name = (code: string) =>
    stations?.stations.find((s) => s.stationCode === code)?.stationDesc ?? code;

  const first = saved[0];
  if (!trip.from && !trip.to && first) {
    const initial =
      swapThisVisit && samePair(first, swapThisVisit)
        ? swapThisVisit
        : defaultDirection(first, now);
    return <Navigate replace to={{ search: savedParams(initial, saved).toString() }} />;
  }

  function updateSaved(updated: SavedTrip[]) {
    if (writeTrips(updated)) {
      setSaveError(false);
      setSaved(updated);
    } else {
      setSaveError(true);
    }
  }

  function toggleSaved() {
    setSwapThisVisit(undefined);
    updateSaved(
      current
        ? saved.filter((item) => item !== current)
        : [...saved, { ...trip, arriveBy: time || undefined }],
    );
  }

  function setTime(value: string) {
    setParams(tripParams(trip, value), { replace: true });
    if (current) {
      const field = current.from === trip.from ? "arriveBy" : "returnBy";
      updateSaved(
        saved.map((item) => (item === current ? { ...item, [field]: value || undefined } : item)),
      );
    }
  }

  const saveButton = (board || current) && (
    <button type="button" className="btn btn-quiet min-h-11" onClick={toggleSaved}>
      <Icon name={current ? "x" : "bookmark"} />
      {current ? "Remove trip" : "Save trip"}
    </button>
  );
  return (
    <div className="page trip">
      <div className="page-inner">
        <PageHeader
          eyebrow="Rail"
          title={
            <>
              My <em>trip</em>
            </>
          }
          description={!complete && "Check your next train and past delays."}
          actions={
            saved.length > 0 ? (
              <select
                className="control min-h-11"
                aria-label="Saved trips"
                value=""
                onChange={(event) => {
                  setSwapThisVisit(undefined);
                  setParams(savedParams(saved[Number(event.target.value)], saved));
                }}
              >
                <option value="" disabled>
                  Saved trips ({saved.length})
                </option>
                {saved.map((item, index) => (
                  <option key={index} value={index}>
                    {name(item.from)} to {name(item.to)}
                  </option>
                ))}
              </select>
            ) : (
              saveButton
            )
          }
        />
        <section className="card trip-route" aria-label="Choose stations">
          {(["from", "to"] as const).map((field) => (
            <button
              type="button"
              key={field}
              className="trip-stop"
              aria-haspopup="dialog"
              onClick={() => setField(field)}
            >
              <span className="text-xs font-medium text-muted">
                {field === "from" ? "From" : "To"}
              </span>
              <span className="flex items-center justify-between gap-2 font-semibold">
                {board?.[field].name || name(trip[field]) || "Choose station"}
                <Icon name="search" className="size-4 shrink-0 text-muted" />
              </span>
            </button>
          ))}
          <button
            type="button"
            className="icon-btn trip-swap"
            aria-label="Swap stations"
            disabled={!trip.from && !trip.to}
            onClick={() => {
              const swapped = reverse(trip);
              setSwapThisVisit(swapped);
              setParams(savedParams(swapped, saved));
            }}
          >
            <Icon name="swap" />
          </button>
          {complete && (
            <div className="trip-deadline">
              <label htmlFor="arrive-by" className="mr-auto text-sm font-semibold">
                Arrive by
                <span className="block text-xs font-normal text-muted" role="status">
                  {deadlineDay && deadlineDay !== "Today" && `${deadlineDay} · `}Irish time
                </span>
              </label>
              <input
                id="arrive-by"
                type="time"
                className="control"
                value={time}
                onChange={(event) => setTime(event.currentTarget.value)}
              />
              {time && (
                <button
                  type="button"
                  className="icon-btn size-11"
                  aria-label="Clear arrival time"
                  onClick={() => setTime("")}
                >
                  <Icon name="x" />
                </button>
              )}
            </div>
          )}
        </section>
        {complete && time && !deadline && (
          <p role="status">The clocks go forward over this time. Choose another arrival time.</p>
        )}
        {saved.length > 0 && saveButton && (
          <div className="-my-2 flex flex-wrap items-center justify-between gap-1">
            <span className="text-sm text-muted">
              {current && (current.from === trip.from ? "As saved" : "Return trip")}
            </span>
            {saveButton}
          </div>
        )}
        {saveError && <p role="status">Couldn’t update saved trips on this device.</p>}
        {trip.from && trip.from === trip.to && <p role="status">Choose two different stations.</p>}
        {complete &&
          (board ? (
            <TripBoard trip={board} failed={Boolean(tripError)} now={now} deadline={deadline} />
          ) : tripError ? (
            <RequestError
              title="Couldn’t load this trip"
              error={tripError}
              onRetry={() => retry({ requestPolicy: "network-only" })}
            />
          ) : (
            <Empty>Checking departures…</Empty>
          ))}
        {field && (
          <TripPicker
            key={field}
            field={field}
            trip={trip}
            stations={stations?.stations}
            error={stationError}
            retry={() => retryStations({ requestPolicy: "network-only" })}
            close={() => setField(null)}
            choose={({ stationCode }) => {
              const route = { ...trip, [field]: stationCode };
              startTransition(() => {
                setParams(savedParams(route, saved));
                setField(!route.from ? "from" : !route.to ? "to" : null);
              });
            }}
          />
        )}
        <p className="text-xs text-muted">Timetable: National Transport Authority, CC BY 4.0</p>
      </div>
    </div>
  );
}
