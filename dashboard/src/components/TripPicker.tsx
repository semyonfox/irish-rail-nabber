import { useLayoutEffect, useRef, useState } from "react";
import type { CombinedError } from "urql";
import type { Trip } from "../utils/trip";
import { stopMeta, stopName, useBusStops } from "../utils/useBusStops";
import RequestError from "./RequestError";
import { Empty, Icon, SearchInput } from "./ui";

export interface Station {
  stationCode: string;
  stationDesc: string;
}

function searchable(text: string) {
  return text.toLowerCase().normalize("NFD").replace(/\p{M}/gu, "");
}

export default function TripPicker({
  field,
  bus,
  trip,
  stations,
  error: railError,
  retry: retryRail,
  choose,
  close,
}: {
  bus: boolean;
  field: keyof Trip;
  trip: Trip;
  stations: Station[] | undefined;
  error: CombinedError | undefined;
  retry: () => void;
  choose: (choice: { code: string; name: string; meta: string }) => void;
  close: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const [query, setQuery] = useState("");
  const other = field === "from" ? trip.to : trip.from;
  const needle = searchable(query.trim());
  const {
    data,
    fetching,
    settledSearch,
    error: busError,
    retry: retryBus,
  } = useBusStops(query, !bus);
  const error = bus ? busError : railError;
  const retry = bus ? () => retryBus({ requestPolicy: "network-only" }) : retryRail;
  const matches = bus
    ? fetching || query.trim() !== settledSearch
      ? undefined
      : data?.busStops
          .filter((stop) => stop.stopId !== other)
          .map((stop) => ({ code: stop.stopId, name: stopName(stop), meta: stopMeta(stop) }))
    : stations
        ?.filter(
          ({ stationCode, stationDesc }) =>
            stationCode !== other && searchable(`${stationDesc} ${stationCode}`).includes(needle),
        )
        .map(({ stationCode, stationDesc }) => ({
          code: stationCode,
          name: stationDesc,
          meta: stationCode,
        }));

  useLayoutEffect(() => {
    const dialog = ref.current;
    dialog?.showModal();
    dialog?.querySelector("input")?.focus();
    return () => dialog?.close();
  }, []);

  return (
    <dialog
      className="help-dialog trip-picker"
      ref={ref}
      aria-labelledby="pick-station"
      onCancel={close}
      onKeyDown={(event) => {
        if (
          event.key === "Enter" &&
          event.target instanceof HTMLInputElement &&
          matches?.[0] &&
          !event.nativeEvent.isComposing
        ) {
          event.preventDefault();
          choose(matches[0]);
        }
        if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
        event.preventDefault();
        const controls = Array.from(
          event.currentTarget.querySelectorAll<HTMLElement>("input, ul button"),
        );
        const index = controls.findIndex((control) => control === event.target);
        controls[index + (event.key === "ArrowDown" ? 1 : -1)]?.focus();
      }}
    >
      <div className="flex items-center justify-between p-4 pb-2">
        <h2 className="card-title" id="pick-station">
          {field === "from" ? "From" : "To"} which {bus ? "stop" : "station"}?
        </h2>
        <button
          type="button"
          className="icon-btn size-11"
          aria-label={bus ? "Close stop search" : "Close station search"}
          onClick={close}
        >
          <Icon name="x" />
        </button>
      </div>
      <SearchInput
        className="mx-4 mb-3"
        value={query}
        onChange={setQuery}
        label={bus ? "Search bus stops" : "Search stations"}
        placeholder={bus ? "Eyre Square or 522041" : "Station name or code"}
      />
      {error ? (
        <RequestError
          bare
          error={error}
          title={bus ? "Couldn’t load stops" : "Couldn’t load stations"}
          onRetry={retry}
        />
      ) : !matches ? (
        <Empty>{bus ? "Searching for stops…" : "Loading stations…"}</Empty>
      ) : matches.length === 0 ? (
        <Empty>
          {bus
            ? "No matching stops. Try another name or stop number."
            : "No matching stations. Try another name or code."}
        </Empty>
      ) : (
        <ul className="overflow-y-auto overscroll-contain border-t border-line" key={query}>
          {matches.map((item) => (
            <li key={item.code}>
              <button
                type="button"
                className={
                  bus
                    ? "bus-stop-option"
                    : "flex min-h-12 w-full cursor-pointer items-center justify-between gap-3 px-4 py-2 text-left hover:bg-wash focus-visible:-outline-offset-2"
                }
                onClick={() => choose(item)}
              >
                {bus ? (
                  <>
                    <span className="bus-stop-pin" aria-hidden="true" />
                    <span>
                      <strong>{item.name}</strong>
                      <small>{item.meta}</small>
                    </span>
                    <Icon name="arrow" />
                  </>
                ) : (
                  <>
                    <span>{item.name}</span>
                    <span className="code shrink-0">{item.meta}</span>
                  </>
                )}
              </button>
            </li>
          ))}
        </ul>
      )}
    </dialog>
  );
}
