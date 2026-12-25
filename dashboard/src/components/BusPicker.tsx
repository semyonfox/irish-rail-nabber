import { useMemo, useState } from "react";
import { gql } from "urql";
import { busVehicleKey, busVehicleRoute, type BusVehicle } from "../utils/busVehicles";
import { usePollingQuery } from "../utils/usePollingQuery";
import Picker from "./Picker";

interface BusPlace {
  tripId: string;
  stopName: string;
  metres: number;
  delayMinutes: number | null;
}

const BUS_PLACES = gql`
  query BusPlaces {
    busPlaces {
      tripId
      stopName
      metres
      delayMinutes
    }
  }
`;

function whereabouts(vehicle: BusVehicle, place: BusPlace | undefined, unknown: string) {
  const reported = Date.parse(vehicle.sourceTimestamp ?? vehicle.fetchedAt);
  const age = Math.max(0, Math.round((Date.now() - reported) / 60_000));
  if (age > 4) return `Last seen ${age} min ago`;
  if (!place) return unknown;
  if (place.metres <= 300) return `Near ${place.stopName}`;
  return age === 0 ? "Between stops, seen just now" : `Between stops, seen ${age} min ago`;
}

function lateness(minutes: number | null | undefined) {
  if (minutes == null) return undefined;
  if (minutes === 0) return "On time";
  return minutes > 0 ? `${minutes} min late` : `${-minutes} min early`;
}

export default function BusPicker({
  vehicles,
  value,
  onChange,
}: {
  vehicles: BusVehicle[];
  value: string | null;
  onChange: (key: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [{ data, error }] = usePollingQuery<{ busPlaces: BusPlace[] }>({
    query: BUS_PLACES,
    pause: !open,
    pollInterval: 30_000,
    requestPolicy: "cache-and-network",
  });

  const options = useMemo(() => {
    const places = new Map(data?.busPlaces.map((place) => [place.tripId, place]));
    const unknown = data || error ? "Nearest stop not known" : "Finding the nearest stop";
    return vehicles
      .map((vehicle) => {
        const place = vehicle.tripId ? places.get(vehicle.tripId) : undefined;
        const fleet = vehicle.vehicleLabel || vehicle.vehicleId;
        return {
          value: busVehicleKey(vehicle),
          group: `${busVehicleRoute(vehicle)} to ${vehicle.headsign || "a destination not reported"}`,
          label: whereabouts(vehicle, place, unknown),
          meta: lateness(place?.delayMinutes),
          detail: fleet ? `Bus ${fleet}` : undefined,
        };
      })
      .sort(
        (left, right) =>
          left.group.localeCompare(right.group, "en-IE", { numeric: true }) ||
          left.value.localeCompare(right.value, "en-IE", { numeric: true }),
      );
  }, [vehicles, data, error]);

  return (
    <Picker
      grouped
      label="Find a live bus"
      className="control picker-trigger mt-3 w-full"
      value={value ?? ""}
      options={options}
      placeholder="Route, destination or stop"
      emptyText="No live buses match. Try a route, destination or stop."
      open={open}
      onOpenChange={setOpen}
      onChange={(option) => onChange(option.value)}
    />
  );
}
