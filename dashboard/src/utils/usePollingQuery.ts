import { useEffect, useRef } from "react";
import { useQuery, type AnyVariables, type DocumentInput, type RequestPolicy } from "urql";

// a visibility resume and a timer can land in the same turn, before urql
// reports fetching. collapse that pair into one request.
export const POLL_COALESCE_MS = 500;

export function canPollNow(input: { visible: boolean; online: boolean; busy: boolean }): boolean {
  return input.visible && input.online && !input.busy;
}

export function shouldIssuePoll(
  lastIssuedAt: number,
  now: number,
  coalesceMs = POLL_COALESCE_MS,
): boolean {
  return now - lastIssuedAt >= coalesceMs;
}

export function usePollingQuery<
  Data = unknown,
  Variables extends AnyVariables = AnyVariables,
>(opts: {
  query: DocumentInput<Data, Variables>;
  variables?: Variables;
  pause?: boolean;
  pollInterval?: number;
  requestPolicy?: RequestPolicy;
}) {
  const [result, reexecute] = useQuery<Data, Variables>({
    query: opts.query,
    variables: opts.variables as Variables,
    requestPolicy: opts.requestPolicy ?? "cache-first",
    pause: opts.pause,
  });

  const fetchingRef = useRef(result.fetching);

  useEffect(() => {
    fetchingRef.current = result.fetching;
  }, [result.fetching]);

  useEffect(() => {
    if (!opts.pollInterval || opts.pause) return;

    let timeout: ReturnType<typeof setTimeout> | undefined;
    let stopped = false;
    let lastIssuedAt = Date.now();
    const interval = opts.pollInterval;

    const clearTimer = () => {
      if (timeout === undefined) return;
      clearTimeout(timeout);
      timeout = undefined;
    };

    const issue = () => {
      const now = Date.now();
      if (
        !canPollNow({
          visible: document.visibilityState === "visible",
          online: navigator.onLine,
          busy: fetchingRef.current,
        }) ||
        !shouldIssuePoll(lastIssuedAt, now)
      ) {
        return;
      }
      lastIssuedAt = now;
      reexecute({ requestPolicy: "network-only" });
    };

    const schedule = () => {
      clearTimer();
      if (stopped || document.visibilityState !== "visible" || !navigator.onLine) return;
      const jitter = 0.9 + Math.random() * 0.2;
      timeout = setTimeout(() => {
        timeout = undefined;
        issue();
        schedule();
      }, interval * jitter);
    };

    const onVisibleOrOnline = () => {
      if (document.visibilityState !== "visible" || !navigator.onLine) {
        clearTimer();
        return;
      }
      issue();
      if (timeout === undefined) schedule();
    };

    schedule();
    document.addEventListener("visibilitychange", onVisibleOrOnline);
    window.addEventListener("online", onVisibleOrOnline);
    window.addEventListener("offline", clearTimer);

    return () => {
      stopped = true;
      clearTimer();
      document.removeEventListener("visibilitychange", onVisibleOrOnline);
      window.removeEventListener("online", onVisibleOrOnline);
      window.removeEventListener("offline", clearTimer);
    };
  }, [opts.pollInterval, opts.pause, reexecute]);

  return [result, reexecute] as const;
}
