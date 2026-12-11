import { useEffect, useState } from "react";

export function nextClockDelay(now: number, intervalMs: number, staleAt: number | null): number {
  if (staleAt == null) return intervalMs;
  const remaining = staleAt - now;
  if (remaining > 0 && remaining < intervalMs) return remaining;
  return intervalMs;
}

export function useNow(intervalMs: number, staleAt: number | null) {
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    let stopped = false;

    const clearTimer = () => {
      if (timer === undefined) return;
      clearTimeout(timer);
      timer = undefined;
    };

    const schedule = (current: number) => {
      clearTimer();
      if (stopped || document.visibilityState !== "visible") return;
      timer = setTimeout(
        () => {
          timer = undefined;
          if (stopped || document.visibilityState !== "visible") return;
          const tick = Date.now();
          setNow(tick);
          schedule(tick);
        },
        nextClockDelay(current, intervalMs, staleAt),
      );
    };

    const onVisibility = () => {
      if (document.visibilityState !== "visible") {
        clearTimer();
        return;
      }
      const current = Date.now();
      setNow(current);
      schedule(current);
    };

    if (document.visibilityState === "visible") schedule(Date.now());
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      stopped = true;
      clearTimer();
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [intervalMs, staleAt]);

  return now;
}
