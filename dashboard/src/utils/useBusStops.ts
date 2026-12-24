import { useEffect, useState } from "react";
import { BUS_STOPS } from "../graphql/queries";
import { usePollingQuery } from "./usePollingQuery";

export interface BusStop {
  stopId: string;
  stopCode: string | null;
  stopName: string | null;
  latitude: number | null;
  longitude: number | null;
}

export function stopMeta(stop: BusStop) {
  if (stop.stopCode) return `Stop ${stop.stopCode}`;
  if (stop.latitude != null && stop.longitude != null) {
    return `${stop.latitude.toFixed(4)}, ${stop.longitude.toFixed(4)}`;
  }
  return "NTA stop";
}

export function stopName(stop: BusStop) {
  return stop.stopName?.trim() || stop.stopCode?.trim() || stop.stopId;
}

export function useBusStops(search: string, pause: boolean) {
  const [settledSearch, setSettledSearch] = useState("");
  useEffect(() => {
    if (pause) return;
    const id = setTimeout(() => setSettledSearch(search.trim()), 250);
    return () => clearTimeout(id);
  }, [search, pause]);

  const [result, retry] = usePollingQuery<{ busStops: BusStop[] }>({
    query: BUS_STOPS,
    pause,
    variables: { search: settledSearch || null, limit: 60 },
  });
  return { ...result, retry, settledSearch };
}
