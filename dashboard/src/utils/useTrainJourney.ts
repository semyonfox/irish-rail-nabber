import { useEffect, useState } from "react";
import { useClient, type CombinedError } from "urql";
import { TRAIN_JOURNEY } from "../graphql/queries";
import type { Movement } from "./journeyStops";
import { dublinDay } from "./trip";

type DatedMovement = Movement & { trainDate: string | null };

export interface TrainJourney {
  stops: Movement[] | undefined;
  askedAt: number | undefined;
  late: boolean;
  error: CombinedError | undefined;
  retry: () => void;
}

const POLL_MS = 15_000;
const LATE_MS = 45_000;
const REPLACE_REQUEST_AFTER_MS = 65_000;

export function useTrainJourney(
  code: string | undefined,
  linkDate: string | undefined,
  liveDate: string | null | undefined,
  now: number,
): TrainJourney {
  const client = useClient();
  const [today, setToday] = useState(() => dublinDay(Date.now()));
  const [attempt, setAttempt] = useState(0);
  const [report, setReport] = useState<{
    link: string;
    key: string;
    stops: DatedMovement[];
    askedAt: number;
  }>();
  const [failure, setFailure] = useState<{ key: string; error: CombinedError }>();

  const link = JSON.stringify([code, linkDate]);
  const own = report?.link === link ? report : undefined;
  const [listed, setListed] = useState({ link, date: liveDate ?? null });
  if (listed.link !== link || (liveDate && listed.date !== liveDate))
    setListed({ link, date: liveDate ?? null });
  const date = linkDate ?? liveDate ?? (listed.link === link ? listed.date : null);
  const key = JSON.stringify([link, date, date === null ? today : null]);
  const [opened, setOpened] = useState({ key, at: now });
  if (opened.key !== key) setOpened({ key, at: now });

  useEffect(() => {
    const clock = setInterval(() => setToday(dublinDay(Date.now())), 1_000);
    return () => clearInterval(clock);
  }, []);

  useEffect(() => {
    if (!code) return;
    let timer: ReturnType<typeof setTimeout>;
    let request: { unsubscribe: () => void } | undefined;
    let askedAt = 0;
    let waiting = false;
    let patience = REPLACE_REQUEST_AFTER_MS;

    const ask = () => {
      clearTimeout(timer);
      request?.unsubscribe();
      const at = Date.now();
      askedAt = at;
      waiting = true;
      timer = setTimeout(poll, patience);
      request = client
        .query<{ trainJourney: DatedMovement[] }>(
          TRAIN_JOURNEY,
          { trainCode: code, trainDate: date },
          { requestPolicy: "network-only" },
        )
        .subscribe(({ data, error }) => {
          if (!waiting || askedAt !== at) return;
          waiting = false;
          clearTimeout(timer);
          if (date === null && dublinDay(Date.now()) !== dublinDay(at)) {
            ask();
            return;
          }
          if (data) {
            setReport({ link, key, stops: data.trainJourney, askedAt: at });
            setFailure(undefined);
          } else if (error) {
            setFailure({ key, error });
          }
          timer = setTimeout(poll, POLL_MS * (0.9 + Math.random() * 0.2));
        });
    };
    const reachable = () => document.visibilityState === "visible" && navigator.onLine;
    const poll = () => {
      if (reachable()) {
        if (waiting) patience = REPLACE_REQUEST_AFTER_MS * 2;
        ask();
      } else timer = setTimeout(poll, POLL_MS);
    };
    const resume = () => {
      if (reachable() && (!waiting || Date.now() - askedAt >= patience)) ask();
    };

    ask();
    document.addEventListener("visibilitychange", resume);
    window.addEventListener("online", resume);
    return () => {
      clearTimeout(timer);
      request?.unsubscribe();
      document.removeEventListener("visibilitychange", resume);
      window.removeEventListener("online", resume);
    };
  }, [attempt, client, code, date, key, link]);

  const sameDay =
    date !== null &&
    own !== undefined &&
    own.stops.length > 0 &&
    own.stops.every((stop) => stop.trainDate === date);
  const shown = own && (own.key === key || sameDay) ? own : undefined;
  const error = failure?.key === key ? failure.error : undefined;
  return {
    stops: shown?.stops,
    askedAt: shown?.askedAt,
    late: now - (shown?.askedAt ?? opened.at) >= LATE_MS,
    error,
    retry: () => setAttempt((count) => count + 1),
  };
}
