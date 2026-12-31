import { useEffect, useMemo, useState } from "react";
import { DELAY_HISTORY } from "../graphql/queries";
import { usePollingQuery } from "./usePollingQuery";

export interface StoredDelayPoint {
  bucket: string;
  avgLateMinutes: number;
  p95LateMinutes: number | null;
  maxLateMinutes: number;
  onTimePct: number;
  eventCount: number;
}

interface DelayHistoryData {
  delayHistory: StoredDelayPoint[];
}

type DelayHistoryVariables = {
  stationCode?: string;
  hours: number;
  bucket: string;
  since?: string;
};

const DB_NAME = "irish-rail-history";
const STORE_NAME = "snapshots";

function openDatabase(): Promise<IDBDatabase> {
  return new Promise<IDBDatabase>((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, 1);
    request.onupgradeneeded = () => request.result.createObjectStore(STORE_NAME);
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

async function readSnapshot(scope: string): Promise<StoredDelayPoint[]> {
  const database = await openDatabase();
  return new Promise<StoredDelayPoint[]>((resolve, reject) => {
    const request = database.transaction(STORE_NAME).objectStore(STORE_NAME).get(scope);
    request.onsuccess = () => resolve((request.result as StoredDelayPoint[] | undefined) ?? []);
    request.onerror = () => reject(request.error);
  }).finally(() => database.close());
}

async function writeSnapshot(scope: string, points: StoredDelayPoint[]) {
  const database = await openDatabase();
  return new Promise<void>((resolve, reject) => {
    const transaction = database.transaction(STORE_NAME, "readwrite");
    transaction.objectStore(STORE_NAME).put(points, scope);
    transaction.oncomplete = () => resolve();
    transaction.onerror = () => reject(transaction.error);
  }).finally(() => database.close());
}

// the answer is complete from `since` on, so an hour missing from it is gone
function mergePoints(
  current: StoredDelayPoint[],
  incoming: StoredDelayPoint[],
  since: string | undefined,
) {
  if (since === undefined) return incoming;
  return [...current.filter((point) => point.bucket < since), ...incoming];
}

export function useHistorySync(stationCode?: string) {
  const scope = stationCode || "network";
  const [points, setPoints] = useState<StoredDelayPoint[]>([]);
  const [loadedScope, setLoadedScope] = useState<string>();
  const loaded = loadedScope === scope;
  // the collector still changes the three latest hours, so ask for them again
  const cursor = loaded ? points.at(-3)?.bucket : undefined;

  useEffect(() => {
    let active = true;
    readSnapshot(scope)
      .catch(() => [])
      .then((stored) => {
        if (!active) return;
        setPoints(stored);
        setLoadedScope(scope);
      });
    return () => {
      active = false;
    };
  }, [scope]);

  const [{ data, operation, fetching, error }, retry] = usePollingQuery<
    DelayHistoryData,
    DelayHistoryVariables
  >({
    query: DELAY_HISTORY,
    variables: { stationCode, hours: 0, bucket: "hour", since: cursor },
    pause: !loaded,
    pollInterval: 300000,
  });

  useEffect(() => {
    if (!loaded || !data?.delayHistory || !operation) return;
    // urql keeps the last station's answer until the next one arrives
    const asked = operation.variables;
    if (asked.stationCode !== stationCode) return;
    let active = true;
    const incoming = data.delayHistory;
    void Promise.resolve().then(() => {
      if (!active) return;
      setPoints((current) => {
        const merged = mergePoints(current, incoming, asked.since);
        void writeSnapshot(scope, merged).catch(() => undefined);
        return merged;
      });
    });
    return () => {
      active = false;
    };
  }, [data?.delayHistory, loaded, operation, scope, stationCode]);

  return useMemo(
    () => ({ points: loaded ? points : [], fetching: !loaded || fetching, error, retry }),
    [error, fetching, loaded, points, retry],
  );
}
