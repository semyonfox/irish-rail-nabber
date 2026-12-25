import { useState } from "react";
import type { CombinedError } from "urql";
import { readStations } from "../utils/savedStations";
import type { SavedTrip } from "../utils/savedTrips";
import type { Trip } from "../utils/trip";
import { stopMeta, stopName, useBusStops } from "../utils/useBusStops";
import Picker from "./Picker";
import RequestError from "./RequestError";
import { Icon } from "./ui";

export interface Station {
  stationCode: string;
  stationDesc: string;
  mainCode: string;
}

export default function TripPicker({
  field,
  bus,
  trip,
  shown,
  saved,
  stations,
  error: railError,
  retry: retryRail,
  open,
  onOpenChange,
  choose,
}: {
  bus: boolean;
  field: keyof Trip;
  trip: Trip;
  shown: string;
  saved: SavedTrip[];
  stations: Station[] | undefined;
  error: CombinedError | undefined;
  retry: () => void;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  choose: (choice: { code: string; name: string; meta: string }) => void;
}) {
  const [query, setQuery] = useState("");
  const mainCode = (code: string) =>
    stations?.find((station) => station.stationCode === code)?.mainCode ?? code;
  const chosen = bus ? trip[field] : mainCode(trip[field]);
  const otherField = field === "from" ? trip.to : trip.from;
  const other = bus ? otherField : mainCode(otherField);
  const {
    data,
    fetching,
    settledSearch,
    error: busError,
    retry: retryBus,
  } = useBusStops(query, !bus || !open);
  const error = bus ? busError : railError;
  const known = open
    ? new Set([
        ...saved.flatMap((item) =>
          item.mode === "bus" ? [] : [mainCode(item.from), mainCode(item.to)],
        ),
        ...readStations().map((station) => mainCode(station.stationCode)),
      ])
    : new Set<string>();
  const stationOptions = stations
    ?.filter((station) => station.stationCode === station.mainCode && station.stationCode !== other)
    .map(({ stationCode, stationDesc }) => ({
      value: stationCode,
      label: stationDesc,
      meta: stationCode,
      group: known.size === 0 ? undefined : known.has(stationCode) ? "Saved" : "All stations",
    }));
  const options = bus
    ? fetching || query.trim() !== settledSearch
      ? undefined
      : data?.busStops
          .filter((stop) => stop.stopId !== other)
          .map((stop) => ({ value: stop.stopId, label: stopName(stop), meta: stopMeta(stop) }))
    : stationOptions && [
        ...stationOptions.filter((option) => option.group === "Saved"),
        ...stationOptions.filter((option) => option.group !== "Saved"),
      ];
  const direction = field === "from" ? "From" : "To";

  return (
    <Picker
      label={`${direction} which ${bus ? "stop" : "station"}?`}
      className="trip-stop"
      value={chosen}
      options={options}
      placeholder={`${direction} which ${bus ? "stop" : "station"}?`}
      emptyText={
        bus
          ? "No matching stops. Try another name or stop number."
          : "No matching stations. Try another name or code."
      }
      open={open}
      onOpenChange={onOpenChange}
      onSearch={bus ? setQuery : undefined}
      problem={
        error ? (
          <RequestError
            bare
            error={error}
            title={bus ? "Couldn’t load stops" : "Couldn’t load stations"}
            onRetry={() => (bus ? retryBus({ requestPolicy: "network-only" }) : retryRail())}
          />
        ) : undefined
      }
      onChange={({ value, label, meta = "" }) => choose({ code: value, name: label, meta })}
    >
      <span className="text-xs font-medium text-muted">{direction}</span>
      <span className="flex items-center justify-between gap-2 font-semibold">
        {shown}
        <Icon name="search" className="size-4 shrink-0 text-muted" />
      </span>
    </Picker>
  );
}
