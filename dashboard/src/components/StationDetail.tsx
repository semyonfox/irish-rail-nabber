import { useState } from "react";
import { STATION_BOARD, type StationBoardData, type StationEvent } from "../graphql/queries";
import { usePollingQuery } from "../utils/usePollingQuery";
import { formatTime, shortDelay } from "../utils/format";
import { readStations, toggleStation } from "../utils/savedStations";
import type { RailStation } from "./TrainMap";
import { DelayPill, Empty, Icon, MiniStat, Segmented, Sheet } from "./ui";
import RequestError from "./RequestError";

interface Props {
  station: Pick<RailStation, "stationCode" | "stationDesc"> &
    Partial<Pick<RailStation, "stationType" | "isDart" | "latitude" | "longitude">>;
  onClose: () => void;
}

function stationTypeLabel(station: Props["station"]) {
  if (station.isDart) return "DART";
  if (station.stationType === "M") return "Mainline";
  if (station.stationType === "S") return "Suburban";
  if (station.stationType === "A") return "Airport";
  return "Rail station";
}

type Board = "departures" | "arrivals";

function eventTime(event: StationEvent, board: Board) {
  return board === "departures"
    ? (event.expectedDeparture ?? event.scheduledDeparture)
    : (event.expectedArrival ?? event.scheduledArrival);
}

function dueLabel(dueIn: number | null) {
  if (dueIn == null) return "-";
  if (dueIn < 0) return "Left";
  if (dueIn === 0) return "Due";
  return `${dueIn} min`;
}

function routeText(event: StationEvent) {
  return `${event.origin || "—"} → ${event.destination || "—"}`;
}

export default function StationDetail({ station, onClose }: Props) {
  const [{ data, fetching, error }, retry] = usePollingQuery<StationBoardData>({
    query: STATION_BOARD,
    variables: { stationCode: station.stationCode, limit: 60 },
    pollInterval: 10000,
  });

  const [kind, setKind] = useState<Board>("departures");
  const [saved, setSaved] = useState(() =>
    readStations().some((item) => item.stationCode === station.stationCode),
  );
  const [saveFailed, setSaveFailed] = useState(false);
  const board = (data?.stationBoard ?? []).filter((event) => eventTime(event, kind));
  const sortedBoard = [...board].sort((a, b) => (a.dueIn ?? 9999) - (b.dueIn ?? 9999));
  const delayed = board.filter((event) => (event.lateMinutes ?? 0) > 5);
  const severe = board.filter((event) => (event.lateMinutes ?? 0) >= 15);
  const dueSoon = board.filter(
    (event) => event.dueIn != null && event.dueIn >= 0 && event.dueIn <= 10,
  );
  const nextEvent = [...board]
    .filter((event) => event.dueIn != null && event.dueIn >= -1)
    .sort((a, b) => (a.dueIn ?? 9999) - (b.dueIn ?? 9999))[0];
  const worstDelay = board.reduce((max, event) => Math.max(max, event.lateMinutes ?? 0), 0);

  return (
    <Sheet
      label="station details"
      onClose={onClose}
      eyebrow={
        <>
          <span className="chip">{station.stationCode}</span>
          {stationTypeLabel(station)}
        </>
      }
      title={station.stationDesc}
      subtitle={
        <span role="status">
          {!data
            ? fetching
              ? "Loading departures…"
              : "Departures unavailable"
            : `${board.length} services on the ${error ? "last loaded" : "latest"} board`}
        </span>
      }
    >
      {error ? (
        <RequestError
          bare
          error={error}
          title={
            data
              ? "Board updates unavailable. Showing last loaded data."
              : "Station board unavailable"
          }
          onRetry={() => retry({ requestPolicy: "network-only" })}
        />
      ) : null}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Segmented
          label="Station board"
          options={[
            { value: "departures", label: "Departures" },
            { value: "arrivals", label: "Arrivals" },
          ]}
          value={kind}
          onChange={setKind}
        />
        <button
          type="button"
          className="btn btn-quiet min-h-11"
          aria-pressed={saved}
          onClick={() => {
            const stored = toggleStation(station);
            setSaveFailed(!stored);
            if (stored) setSaved(!saved);
          }}
        >
          <Icon name="bookmark" />
          {saved ? "Saved" : "Save"}
        </button>
      </div>
      {saveFailed ? (
        <p role="status">
          This browser isn’t letting Traein store anything, so the station wasn’t saved. Check its
          site data settings and try again.
        </p>
      ) : null}
      {fetching && !data ? <Empty>Loading departures…</Empty> : null}
      {board.length > 0 ? (
        <div className="grid grid-cols-2 gap-2">
          <MiniStat label="Due in 10 min" value={dueSoon.length} />
          <MiniStat label="Worst delay" value={shortDelay(worstDelay)} />
          <MiniStat
            label="Delayed"
            value={delayed.length}
            tone={delayed.length > 0 ? "warn" : undefined}
          />
          <MiniStat
            label="Severe"
            value={severe.length}
            tone={severe.length > 0 ? "bad" : undefined}
          />
        </div>
      ) : null}

      {nextEvent ? (
        <div className="rounded-2xl bg-brand-soft p-4">
          <div className="section-label !text-brand">
            <span>Next movement</span>
            <span className="font-semibold">{dueLabel(nextEvent.dueIn)}</span>
          </div>
          <div className="flex items-center justify-between gap-3">
            <div className="flex min-w-0 items-baseline gap-3">
              <span className="font-mono text-[26px] font-semibold tracking-[-0.03em]">
                {formatTime(eventTime(nextEvent, kind))}
              </span>
              <div className="min-w-0">
                <div className="break-words font-semibold">{routeText(nextEvent)}</div>
                <div className="code">
                  {nextEvent.trainCode} · {kind === "departures" ? "departs" : "arrives"}
                </div>
              </div>
            </div>
            <DelayPill minutes={nextEvent.lateMinutes} />
          </div>
          {nextEvent.lastLocation ? (
            <div className="mt-2 break-words text-[12.5px] text-ink-2">
              {nextEvent.lastLocation}
            </div>
          ) : null}
        </div>
      ) : null}

      <div>
        <div className="section-label">
          <span>Live board</span>
          {fetching ? <span className="code">Updating…</span> : null}
        </div>
        {board.length === 0 && !fetching && !error ? (
          <Empty className="!min-h-24">
            No {kind} reported. Check the other board or try again in a moment.
          </Empty>
        ) : null}
        {sortedBoard.map((event) => {
          const scheduled = event.scheduledArrival || event.scheduledDeparture;
          const expected = event.expectedArrival || event.expectedDeparture;
          return (
            <div key={`${event.trainCode}-${scheduled}-${expected}`} className="board-row">
              <span className="board-time">{formatTime(eventTime(event, kind))}</span>
              <div className="min-w-0">
                <div className="break-words text-[14.5px] font-semibold">{routeText(event)}</div>
                <div className="break-words text-[12.5px] text-muted">
                  <span className="code">{event.trainCode}</span> · Due {dueLabel(event.dueIn)}
                  {event.lastLocation ? ` · ${event.lastLocation}` : ""}
                </div>
              </div>
              <DelayPill minutes={event.lateMinutes} />
            </div>
          );
        })}
      </div>

      {station.latitude != null && station.longitude != null ? (
        <div className="code">
          {station.latitude.toFixed(4)}, {station.longitude.toFixed(4)}
        </div>
      ) : null}
    </Sheet>
  );
}
