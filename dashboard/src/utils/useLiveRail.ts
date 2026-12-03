import { useEffect, useState } from "react";
import { LIVE_RAIL_OVERVIEW } from "../graphql/queries";
import { parseLiveRailPayload, type LiveRailOverviewData } from "./liveRailPayload";
import { usePollingQuery } from "./usePollingQuery";

const FIRST_PAYLOAD_TIMEOUT_MS = 10_000;
// the server pushes every 15 s, so this much silence means a stalled stream
// even if keep-alive comments are still holding the connection open
const STALL_TIMEOUT_MS = 40_000;
// only a stream that stayed up this long earns a reset of the backoff
const STABLE_STREAM_MS = 60_000;
const MAX_RECONNECT_DELAY_MS = 60_000;

export function useLiveRail() {
  const [status, setStatus] = useState<"connecting" | "live" | "fallback">("connecting");
  const [pushed, setPushed] = useState<LiveRailOverviewData>();
  const usingPoll = status === "fallback";
  const [poll, retry] = usePollingQuery<LiveRailOverviewData>({
    query: LIVE_RAIL_OVERVIEW,
    variables: { boardLimit: 100, boardMinutes: 45 },
    pause: !usingPoll,
    requestPolicy: "network-only",
    pollInterval: 60_000,
  });

  const [latest, setLatest] = useState({ pushed, polled: poll.data, data: pushed });
  if (pushed !== latest.pushed || poll.data !== latest.polled) {
    // a paused urql query can retain an older result, or clear it on failure
    let data = latest.data;
    if (pushed !== latest.pushed) data = pushed;
    else if (usingPoll && poll.data) data = poll.data;
    setLatest({ pushed, polled: poll.data, data });
  }

  useEffect(() => {
    let source: EventSource | undefined;
    let connectTimeout: ReturnType<typeof setTimeout> | undefined;
    let reconnectTimeout: ReturnType<typeof setTimeout> | undefined;
    let reconnectDelay = 1_000;
    let liveSince: number | undefined;

    const canConnect = () => document.visibilityState === "visible" && navigator.onLine;

    function disconnect() {
      liveSince = undefined;
      source?.close();
      source = undefined;
      clearTimeout(connectTimeout);
      clearTimeout(reconnectTimeout);
      connectTimeout = undefined;
      reconnectTimeout = undefined;
    }

    function fallBack() {
      if (liveSince !== undefined && Date.now() - liveSince >= STABLE_STREAM_MS) {
        reconnectDelay = 1_000;
      }
      disconnect();
      if (!canConnect()) return;

      setStatus("fallback");
      const delay = reconnectDelay * (0.5 + Math.random() * 0.5);
      reconnectDelay = Math.min(reconnectDelay * 2, MAX_RECONNECT_DELAY_MS);
      reconnectTimeout = setTimeout(() => {
        reconnectTimeout = undefined;
        connect();
      }, delay);
    }

    function connect() {
      if (!canConnect() || source || reconnectTimeout !== undefined) return;
      if (typeof EventSource === "undefined") {
        setStatus("fallback");
        return;
      }

      let connection: EventSource;
      try {
        connection = new EventSource("/live/rail");
      } catch {
        fallBack();
        return;
      }

      source = connection;
      connectTimeout = setTimeout(fallBack, FIRST_PAYLOAD_TIMEOUT_MS);
      connection.onerror = () => {
        if (source === connection) fallBack();
      };
      connection.onmessage = (event: MessageEvent<unknown>) => {
        if (source !== connection) return;
        const data = typeof event.data === "string" ? parseLiveRailPayload(event.data) : undefined;
        if (!data) {
          fallBack();
          return;
        }

        clearTimeout(connectTimeout);
        connectTimeout = setTimeout(fallBack, STALL_TIMEOUT_MS);
        liveSince ??= Date.now();
        setPushed(data);
        setStatus("live");
      };
    }

    function syncConnection() {
      if (canConnect()) connect();
      else disconnect();
    }

    syncConnection();
    document.addEventListener("visibilitychange", syncConnection);
    window.addEventListener("online", syncConnection);
    window.addEventListener("offline", syncConnection);
    return () => {
      disconnect();
      document.removeEventListener("visibilitychange", syncConnection);
      window.removeEventListener("online", syncConnection);
      window.removeEventListener("offline", syncConnection);
    };
  }, []);

  return [
    {
      data: latest.data,
      fetching: status === "connecting" || (usingPoll && poll.fetching),
      error: usingPoll ? poll.error : undefined,
    },
    retry,
  ] as const;
}
