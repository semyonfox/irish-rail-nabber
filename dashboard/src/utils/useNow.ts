import { useEffect, useState } from "react";

export function nextClockDelay(now: number, intervalMs: number, staleAt: number | null): number {
  if (staleAt == null) return intervalMs;
  const remaining = staleAt - now;
  if (remaining > 0 && remaining < intervalMs) return remaining;
  return intervalMs;
}

// ticks while the tab is visible. staleAt, when set, wakes the clock at that
// instant so a feed can flip offline without a one-second interval.
export function useNow(intervalMs: number, staleAt: number | null) {
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    let stopped = false;

    const arm = () => {
      if (stopped || document.visibilityState !== "visible") return;
      const current = Date.now();
      setNow(current);
      timer = setTimeout(arm, nextClockDelay(current, intervalMs, staleAt));
    };

    const onVisibility = () => {
      if (timer !== undefined) {
        clearTimeout(timer);
        timer = undefined;
      }
      if (document.visibilityState === "visible") arm();
    };

    onVisibility();
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      stopped = true;
      if (timer !== undefined) clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [intervalMs, staleAt]);

  return now;
}
