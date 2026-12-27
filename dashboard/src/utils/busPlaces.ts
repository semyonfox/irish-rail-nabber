import { gql } from "urql";
import type { BusVehicle } from "./busVehicles";
import { usePollingQuery } from "./usePollingQuery";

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

export function vehicleAge(vehicle: BusVehicle, now: number) {
  const reported = Date.parse(vehicle.sourceTimestamp ?? vehicle.fetchedAt);
  return Math.max(0, Math.round((now - reported) / 60_000));
}

export function useBusPlaces(pause: boolean) {
  const [{ data, error }] = usePollingQuery<{ busPlaces: BusPlace[] }>({
    query: BUS_PLACES,
    pause,
    pollInterval: 30_000,
    requestPolicy: "cache-and-network",
  });
  const places = new Map(data?.busPlaces.map((place) => [place.tripId, place]));
  const unknown = data || error ? "Nearest stop not known" : "Finding the nearest stop";
  return (vehicle: BusVehicle, now: number) => {
    const place = vehicle.tripId ? places.get(vehicle.tripId) : undefined;
    const age = vehicleAge(vehicle, now);
    const seen = age === 0 ? "seen just now" : `seen ${age} min ago`;
    const label =
      age > 4
        ? `Last ${seen}`
        : !place
          ? unknown
          : place.metres <= 300
            ? `Near ${place.stopName}`
            : `Between stops, ${seen}`;
    return { label, delayMinutes: place?.delayMinutes };
  };
}

export function lateness(minutes: number | null | undefined) {
  if (minutes == null) return undefined;
  if (minutes === 0) return "On time";
  return minutes > 0 ? `${minutes} min late` : `${-minutes} min early`;
}
