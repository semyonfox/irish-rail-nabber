import { startTransition, useState } from "react";
import { Navigate, useSearchParams } from "react-router-dom";
import RequestError from "../components/RequestError";
import TripBoard from "../components/TripBoard";
import TripPicker, { type Station } from "../components/TripPicker";
import { Empty, Icon, PageHeader } from "../components/ui";
import { RAIL_TRIP, type RailTrip } from "../graphql/trip";
import { STATIONS } from "../graphql/queries";
import { readTrips, writeTrips } from "../utils/savedTrips";
import { defaultDirection, reverse, type Trip } from "../utils/trip";
import { usePollingQuery } from "../utils/usePollingQuery";
import "./trip.css";

function samePair(a: Trip, b: Trip) {
  return (a.from === b.from && a.to === b.to) || (a.from === b.to && a.to === b.from);
}

// a swap survives a visit to the map, but never changes the saved morning direction
let swapped: Trip | undefined;

export default function MyTrip() {
  const [params, setParams] = useSearchParams();
  const [saved, setSaved] = useState(readTrips);
  const [openedAt] = useState(Date.now);
  const [field, setField] = useState<keyof Trip | null>(null);
  const trip = {
    from: params.get("from")?.trim().toUpperCase() ?? "",
    to: params.get("to")?.trim().toUpperCase() ?? "",
  };
  const complete = Boolean(trip.from && trip.to && trip.from !== trip.to);
  const [{ data, error, operation }, retry] = usePollingQuery<{ railTrip: RailTrip }, Trip>({
    query: RAIL_TRIP,
    variables: trip,
    pause: !complete,
    requestPolicy: "network-only",
    pollInterval: 30_000,
  });
  const [last, setLast] = useState<RailTrip>();
  if (data?.railTrip && data.railTrip !== last) setLast(data.railTrip);
  // urql can retain the previous route while the new query is in flight
  const board = last?.from.code === trip.from && last.to.code === trip.to ? last : undefined;
  const tripError =
    operation?.variables.from === trip.from && operation.variables.to === trip.to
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
      swapped && samePair(first, swapped) ? swapped : defaultDirection(first, openedAt);
    return <Navigate replace to={{ search: new URLSearchParams(initial).toString() }} />;
  }

  function toggleSaved() {
    const updated = current ? saved.filter((item) => item !== current) : [...saved, trip];
    if (writeTrips(updated)) {
      swapped = undefined;
      setSaveError(false);
      setSaved(updated);
    } else {
      setSaveError(true);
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
                  swapped = undefined;
                  setParams(saved[Number(event.target.value)]);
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
              swapped = reverse(trip);
              setParams(swapped);
            }}
          >
            <Icon name="swap" />
          </button>
        </section>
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
            <TripBoard trip={board} failed={Boolean(tripError)} />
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
                setParams(route);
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
