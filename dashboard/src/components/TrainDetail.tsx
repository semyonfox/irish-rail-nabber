import { TRAIN_JOURNEY } from "../graphql/queries";
import { usePollingQuery } from "../utils/usePollingQuery";
import JourneyStops from "./JourneyStops";
import { railStops, type Movement } from "../utils/journeyStops";
import type { TripTrain } from "../graphql/trip";
import { heustonNotice, type Trip } from "../utils/trip";
import { shortDelay } from "../utils/format";
import { DelayPill, Empty, MiniStat, Sheet } from "./ui";
import RequestError from "./RequestError";

interface Props {
  trainCode: string;
  trainDate: string | null;
  onClose: () => void;
  trip?: Trip & { train: TripTrain; now: number };
  stale?: boolean;
}

export default function TrainDetail({ trainCode, trainDate, onClose, trip, stale }: Props) {
  const [{ data, fetching, error }, retry] = usePollingQuery<{ trainJourney: Movement[] }>({
    query: TRAIN_JOURNEY,
    variables: { trainCode, trainDate },
    requestPolicy: trip ? "network-only" : "cache-first",
    pollInterval: 15000,
  });

  const stops = [...(data?.trainJourney ?? [])].sort((a, b) => a.locationOrder - b.locationOrder);
  const origin = stops[0]?.trainOrigin ?? "";
  const destination = stops[0]?.trainDestination ?? "";
  // the feed fills the arrival at an origin and the departure at a destination
  // with 00:00, so only the other side of those two calls is real
  const cancelled = trip?.train.state === "CANCELLED";
  const rows = railStops(stops, trip?.from, cancelled);
  const position = rows.findLast((row) => row.label !== "Expected");
  const notice = trip && position && heustonNotice(trip.train, trip.to, trip.now, position.code);
  const completedStops = rows.filter((row) => row.label !== "Expected").length;
  const progress = rows.length > 0 ? Math.round((completedStops / rows.length) * 100) : 0;
  const nextStop = rows.find(
    (row) => row.label === "Expected" && row.time && row.sequence > (position?.sequence ?? -1),
  );
  const delays = rows.flatMap((row) => (row.delay === null ? [] : [row.delay]));
  const delayedStops = delays.filter((delay) => delay >= 5);
  const severeStops = delays.filter((delay) => delay >= 15);

  return (
    <Sheet
      label="train details"
      onClose={onClose}
      eyebrow={
        <>
          Train <span className="chip">{trainCode}</span>
        </>
      }
      title={origin && destination ? `${origin} to ${destination}` : `Train ${trainCode}`}
      subtitle={
        trip ? (
          <>
            {cancelled && <p className="font-bold text-bad">Cancelled</p>}
            {stale && <p role="status">Live times may be out of date.</p>}
            {position && (
              <p>
                {notice ?? `Last report · ${position.label} ${position.name} at ${position.time}`}
              </p>
            )}
          </>
        ) : stops.length > 0 ? (
          `${stops.length} calling points · ${progress}% complete`
        ) : undefined
      }
    >
      {fetching && !data ? <Empty>Loading journey…</Empty> : null}
      {error ? (
        <RequestError
          bare
          error={error}
          title={
            data ? "Journey updates unavailable. Showing last loaded data." : "Journey unavailable"
          }
          onRetry={() => retry({ requestPolicy: "network-only" })}
        />
      ) : null}
      {!fetching && !error && stops.length === 0 ? (
        <Empty>No station-by-station journey has been captured for this train yet.</Empty>
      ) : null}

      {!trip && stops.length > 0 && (
        <>
          <div className="grid grid-cols-2 gap-2">
            <MiniStat label="Stops" value={stops.length} />
            <MiniStat
              label="Worst"
              value={shortDelay(delays.length ? Math.max(...delays) : null)}
            />
            <MiniStat
              label="Late stops"
              value={delayedStops.length}
              tone={delayedStops.length > 0 ? "warn" : undefined}
            />
            <MiniStat
              label="Severe stops"
              value={severeStops.length}
              tone={severeStops.length > 0 ? "bad" : undefined}
            />
          </div>

          <div className="rounded-2xl border border-line p-4">
            <div className="section-label">
              <span>Journey progress</span>
              <span className="code">{progress}%</span>
            </div>
            <div className="meter">
              <span style={{ width: `${progress}%` }} />
            </div>
            {nextStop ? (
              <div className="mt-4 flex items-center justify-between gap-3">
                <div className="min-w-0">
                  <div className="text-[12.5px] text-muted">Next stop</div>
                  <div className="break-words font-semibold">{nextStop.name}</div>
                </div>
                <div className="flex shrink-0 items-center gap-3">
                  <span className="board-time">{nextStop.time}</span>
                  <DelayPill minutes={nextStop.delay} />
                </div>
              </div>
            ) : null}
          </div>
        </>
      )}
      {rows.length > 0 && (
        <JourneyStops
          stops={rows}
          trip={trip}
          position={position}
          stale={stale || Boolean(error)}
        />
      )}
    </Sheet>
  );
}
