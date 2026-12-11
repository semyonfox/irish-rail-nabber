import { useFocusEffect } from "expo-router";
import { useCallback, useRef, useState } from "react";
import { AppState, Platform, type AppStateStatus } from "react-native";

import { OfflineError } from "./api";
import { pollingPaused, readAppPhase } from "./app-phase";

export { pollingPaused };

type Load<T> = (signal: AbortSignal) => Promise<T>;

type Snapshot<T> =
  | {
      kind: "loading";
      data?: undefined;
      error?: undefined;
      updatedAt?: undefined;
    }
  | { kind: "ready"; data: T; error?: undefined; updatedAt: number }
  | {
      kind: "error";
      data: T | undefined;
      error: string;
      offline: boolean;
      updatedAt?: number;
    };

const MAX_BACKOFF_MS = 300_000;

function isOffline(error: unknown) {
  return (
    error instanceof OfflineError ||
    (error instanceof Error && error.name === "OfflineError")
  );
}

function nextDelay(interval: number, failures: number) {
  if (failures <= 0) return interval;
  const cap = Math.max(interval, MAX_BACKOFF_MS);
  return Math.min(interval * 2 ** Math.min(failures, 6), cap);
}

export function useResource<T>(
  load: Load<T>,
  options: { interval?: number; maxAge?: number } = {},
) {
  const { interval = 0, maxAge = interval } = options;
  const [result, setResult] = useState<{
    load: Load<T>;
    snapshot: Snapshot<T>;
  }>();
  const [refreshing, setRefreshing] = useState(false);
  const cache = useRef<{ load: Load<T>; data: T; at: number } | undefined>(
    undefined,
  );
  const runNow = useRef<(() => Promise<void>) | null>(null);

  useFocusEffect(
    useCallback(() => {
      let disposed = false;
      let failed = false;
      let failures = 0;
      let interrupted = false;
      let phase: AppStateStatus = readAppPhase();
      let job: { controller: AbortController; done: Promise<void> } | undefined;
      let timer: ReturnType<typeof setTimeout> | undefined;

      if (cache.current && cache.current.load !== load) {
        cache.current = undefined;
      }

      const currentCache = () =>
        cache.current?.load === load ? cache.current : undefined;

      function stopTimer() {
        if (timer !== undefined) {
          clearTimeout(timer);
          timer = undefined;
        }
      }

      function scheduleNext(delayMs?: number) {
        stopTimer();
        if (disposed || interval <= 0 || pollingPaused(phase)) return;
        const delay = delayMs ?? nextDelay(interval, failures);
        timer = setTimeout(() => {
          timer = undefined;
          void update();
        }, delay);
      }

      function abortJob() {
        if (!job) return;
        job.controller.abort();
        job = undefined;
        if (!disposed) interrupted = true;
      }

      function update() {
        if (disposed || pollingPaused(phase)) return Promise.resolve();
        if (job) return job.done;
        stopTimer();
        const controller = new AbortController();
        const done = Promise.resolve()
          .then(() => load(controller.signal))
          .then(
            (data) => {
              if (controller.signal.aborted || disposed) return;
              failed = false;
              failures = 0;
              interrupted = false;
              const at = Date.now();
              cache.current = { load, data, at };
              setResult({
                load,
                snapshot: { kind: "ready", data, updatedAt: at },
              });
            },
            (error: unknown) => {
              if (controller.signal.aborted || disposed) return;
              failed = true;
              failures += 1;
              const message =
                error instanceof Error
                  ? error.message
                  : "Could not load this data.";
              const existing = currentCache();
              setResult({
                load,
                snapshot: {
                  kind: "error",
                  data: existing?.data,
                  error: message,
                  offline: isOffline(error),
                  updatedAt: existing?.at,
                },
              });
            },
          )
          .finally(() => {
            if (job?.controller === controller) job = undefined;
            if (!disposed && !pollingPaused(phase)) scheduleNext();
          });
        job = { controller, done };
        return done;
      }

      function fromCacheOrUpdate() {
        if (pollingPaused(phase)) return;
        const existing = currentCache();
        const age = existing ? Date.now() - existing.at : Infinity;
        if (failed || interrupted || !existing || age >= maxAge) {
          interrupted = false;
          void update();
        } else if (interval > 0) {
          scheduleNext(Math.max(1000, interval - age));
        }
      }

      function applyPhase(state: AppStateStatus, initial: boolean) {
        const wasPaused = pollingPaused(phase);
        phase = state;
        if (pollingPaused(state)) {
          stopTimer();
          abortJob();
          return;
        }
        if (initial || wasPaused) {
          failures = 0;
          fromCacheOrUpdate();
        }
      }

      runNow.current = () => {
        failures = 0;
        return update();
      };
      applyPhase(readAppPhase(), true);
      const subscription = AppState.addEventListener("change", (state) => {
        applyPhase(state, false);
      });

      let removeOnline = () => {};
      if (Platform.OS === "web" && typeof window !== "undefined") {
        const onOnline = () => {
          if (failed) {
            failures = 0;
            fromCacheOrUpdate();
          }
        };
        window.addEventListener("online", onOnline);
        removeOnline = () => window.removeEventListener("online", onOnline);
      }

      return () => {
        disposed = true;
        runNow.current = null;
        stopTimer();
        abortJob();
        subscription.remove();
        removeOnline();
      };
    }, [load, interval, maxAge]),
  );

  const refresh = useCallback(async () => {
    if (!runNow.current) return;
    setRefreshing(true);
    try {
      await runNow.current();
    } finally {
      setRefreshing(false);
    }
  }, []);

  const snapshot: Snapshot<T> =
    result?.load === load ? result.snapshot : { kind: "loading" };
  return {
    ...snapshot,
    offline: snapshot.kind === "error" && snapshot.offline,
    refreshing,
    refresh,
  };
}
