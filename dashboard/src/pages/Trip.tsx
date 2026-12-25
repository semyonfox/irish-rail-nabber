import { startTransition, useEffect, useState } from "react";
import { Navigate, useSearchParams } from "react-router-dom";
import { useClient } from "urql";
import BusAttribution from "../components/BusAttribution";
import RequestError from "../components/RequestError";
import TripAlerts from "../components/TripAlerts";
import TripBoard from "../components/TripBoard";
import TripPicker, { type Station } from "../components/TripPicker";
import { Empty, Icon, PageHeader } from "../components/ui";
import { BUS_TRIP, RAIL_TRIP, type BusTrip, type RailTrip } from "../graphql/trip";
import { STATIONS } from "../graphql/queries";
import { deleteTripAlerts } from "../utils/alerts";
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
  tripBoard,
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
  const [stopNames, setStopNames] = useState(new Map<string, string>());
  const mode = params.get("mode");
  const bus = mode === "bus";
  function code(field: keyof Trip) {
    const value = params.get(field)?.trim() ?? "";
    return bus ? value : value.toUpperCase();
  }
  const trip = { from: code("from"), to: code("to") };
  const complete = Boolean(trip.from && trip.to && trip.from !== trip.to);
  const param = params.get("arriveBy");
  const time = !bus && validTime(param) ? param : "";
  const deadline = arrivalDeadline(time, now);
  const deadlineDay = deadline && dayLabel(deadline, now);
  const [{ data, error, operation }, retry] = usePollingQuery<
    { railTrip: RailTrip } | { busTrip: BusTrip },
    Trip & { arriveBy?: string }
  >({
    query: bus ? BUS_TRIP : RAIL_TRIP,
    variables: { ...trip, arriveBy: deadline },
    pause: !complete,
    requestPolicy: "network-only",
    pollInterval: 30_000,
  });
  const [last, setLast] = useState<{
    board: RailTrip | BusTrip;
    deadline?: string;
    interrupted?: boolean;
  }>();
  useEffect(() => {
    const offline = () => setLast((last) => last && { ...last, interrupted: true });
    window.addEventListener("offline", offline);
    return () => window.removeEventListener("offline", offline);
  }, []);
  const result = data && ("busTrip" in data ? data.busTrip : data.railTrip);
  if (result && result !== last?.board) {
    setLast({ board: result, deadline: operation?.variables.arriveBy });
  }
  const board =
    last?.board.from.code === trip.from &&
    last.board.to.code === trip.to &&
    "buses" in last.board === bus &&
    last.deadline === deadline
      ? last.board
      : undefined;
  const tripError =
    operation?.variables.from === trip.from &&
    operation.variables.to === trip.to &&
    operation.variables.arriveBy === deadline
      ? error
      : undefined;
  const current = saved.find((item) =>
    item.mode === "bus"
      ? bus && item.from === trip.from && item.to === trip.to
      : !bus && samePair(item, trip),
  );
  const client = useClient();
  const [saveError, setSaveError] = useState<string>();
  const [{ data: stations, error: stationError }, retryStations] = usePollingQuery<{
    stations: Station[];
  }>({
    query: STATIONS,
    pause: (bus || (complete && !field)) && !saved.some((item) => item.mode !== "bus"),
  });
  const name = (code: string) =>
    stations?.stations.find((s) => s.stationCode === code)?.stationDesc ?? code;

  function stopLabel(field: keyof Trip) {
    const id = trip[field];
    if (!id) return "Choose stop";
    if (current?.mode === "bus") return field === "from" ? current.fromName : current.toName;
    return stopNames.get(id) ?? (board ? `${board[field].name} · ${id}` : id);
  }

  // a tapped alert only knows the stops, so bring back the saved arrival time
  if (params.has("alert"))
    return (
      <Navigate
        replace
        to={{ search: savedParams(bus ? { ...trip, mode: "bus" } : trip, saved).toString() }}
      />
    );

  const first = mode ? saved.find((item) => (item.mode === "bus") === bus) : saved[0];
  if (!trip.from && !trip.to && first) {
    const initial =
      first.mode === "bus"
        ? first
        : swapThisVisit && samePair(first, swapThisVisit)
          ? swapThisVisit
          : defaultDirection(first, now);
    return <Navigate replace to={{ search: savedParams(initial, saved).toString() }} />;
  }

  function updateSaved(updated: SavedTrip[]) {
    if (writeTrips(updated)) {
      setSaveError(undefined);
      setSaved(updated);
    } else {
      setSaveError("Couldn’t update saved trips on this device.");
    }
  }

  const alertRoute = { ...trip, mode: bus ? ("BUS" as const) : ("RAIL" as const) };

  async function toggleSaved() {
    if (!bus) setSwapThisVisit(undefined);
    const newTrip: SavedTrip = bus
      ? { ...trip, mode: "bus", fromName: stopLabel("from"), toName: stopLabel("to") }
      : { ...trip, arriveBy: time || undefined };
    if (current) {
      try {
        await deleteTripAlerts(client, alertRoute);
      } catch {
        setSaveError("Couldn’t turn off this trip’s delay alerts, so it was kept.");
        return;
      }
    }
    updateSaved(current ? saved.filter((item) => item !== current) : [...saved, newTrip]);
  }

  function setTime(value: string) {
    setParams(tripParams(trip, value), { replace: true });
    if (current && current.mode !== "bus") {
      const field = current.from === trip.from ? "arriveBy" : "returnBy";
      updateSaved(
        saved.map((item) => (item === current ? { ...item, [field]: value || undefined } : item)),
      );
    }
  }

  const saveButton = (board || current) && (
    <button type="button" className="btn btn-quiet min-h-11" onClick={() => void toggleSaved()}>
      <Icon name={current ? "x" : "bookmark"} />
      {current ? "Remove trip" : "Save trip"}
    </button>
  );
  return (
    <div className={bus ? "page trip bus-page" : "page trip"}>
      <div className="page-inner">
        <PageHeader
          eyebrow={bus ? "Bus" : "Rail"}
          title={
            <>
              My <em>trip</em>
            </>
          }
          description={
            !complete &&
            (bus
              ? "Check your next bus for delays or cancellations."
              : "Check your next train and past delays.")
          }
          actions={
            saved.length > 0 ? (
              <select
                className="control min-h-11"
                aria-label="Saved trips"
                value=""
                onChange={(event) => {
                  const item = saved[Number(event.target.value)];
                  if (item.mode !== "bus") setSwapThisVisit(undefined);
                  setParams(savedParams(item, saved));
                }}
              >
                <option value="" disabled>
                  Saved trips ({saved.length})
                </option>
                {saved.map((item, index) => (
                  <option key={index} value={index}>
                    {item.mode === "bus"
                      ? `Bus · ${item.fromName} to ${item.toName}`
                      : `${name(item.from)} to ${name(item.to)}`}
                  </option>
                ))}
              </select>
            ) : (
              saveButton
            )
          }
        />
        <section
          className="card trip-route"
          aria-label={bus ? "Choose bus stops" : "Choose stations"}
        >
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
                {bus
                  ? stopLabel(field)
                  : board?.[field].name || name(trip[field]) || "Choose station"}
                <Icon name="search" className="size-4 shrink-0 text-muted" />
              </span>
            </button>
          ))}
          {!bus && (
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
          )}
          {!bus && complete && (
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
        {saveError && <p role="status">{saveError}</p>}
        {current && board && (
          <TripAlerts
            key={`${trip.from}-${trip.to}`}
            route={alertRoute}
            departure={
              tripBoard("buses" in board ? board.buses : board.trains, now).next?.scheduledDeparture
            }
          />
        )}
        {trip.from && trip.from === trip.to && (
          <p role="status">Choose two different {bus ? "stops" : "stations"}.</p>
        )}
        {complete &&
          (board ? (
            <TripBoard
              trip={board}
              failed={Boolean(tripError)}
              interrupted={last?.interrupted}
              now={now}
              deadline={deadline}
            />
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
            bus={bus}
            field={field}
            trip={trip}
            stations={stations?.stations}
            error={stationError}
            retry={() => retryStations({ requestPolicy: "network-only" })}
            close={() => setField(null)}
            choose={({ code, name, meta }) => {
              if (bus) setStopNames(new Map(stopNames).set(code, `${name} · ${meta}`));
              const route = { ...trip, [field]: code };
              startTransition(() => {
                setParams(savedParams(bus ? { ...route, mode: "bus" } : route, saved));
                setField(!route.from ? "from" : !route.to ? "to" : null);
              });
            }}
          />
        )}
        {bus ? (
          <BusAttribution />
        ) : (
          <p className="text-xs text-muted">Timetable: National Transport Authority, CC BY 4.0</p>
        )}
      </div>
    </div>
  );
}
