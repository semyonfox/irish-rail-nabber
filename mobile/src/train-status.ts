import { delayStatus, delayTone, type DelayStatus } from "./delay";
import type { Call, journeyCalls } from "./journey";
import { spokenDelay } from "./stop-list";

export type TrainStatus = {
  headline: string;
  tone: DelayStatus["tone"];
  detail: string | null;
};

const minutesOf = (time: string) =>
  Number(time.slice(0, 2)) * 60 + Number(time.slice(3, 5));

// ADR-0005
function passed(time: string | null, clock: string) {
  if (!time) return false;
  const late = minutesOf(clock) - minutesOf(time);
  return ((late + 720 + 1440) % 1440) - 720 > 2;
}

function times({ time, scheduled }: Call) {
  if (!time) return scheduled ? ` at ${scheduled}` : "";
  return scheduled && scheduled !== time
    ? ` at ${time}, scheduled ${scheduled}`
    : ` at ${time}`;
}

const lower = (minutes: number) => {
  const text = spokenDelay(minutes);
  return minutes === 0 ? "on time" : text;
};

// how late one train is, from its own stops. every wording has to survive a
// feed that skips stations, so a guess is never dressed up as a report
export function trainStatus(
  { calls, position, marker }: ReturnType<typeof journeyCalls>,
  {
    clock,
    cancelled = false,
    stale = false,
  }: { clock: string; cancelled?: boolean; stale?: boolean },
): TrainStatus {
  if (cancelled) return { headline: "Cancelled", tone: "bad", detail: null };
  const current = calls[position];
  if (!current)
    return { headline: "No delay reported", tone: "secondary", detail: null };

  const reported = calls
    .slice(0, position + 1)
    .findLast(
      ({ event, delay }) =>
        (event === "Left" || event === "Arrived") && delay !== null,
    );
  if (stale)
    return {
      headline:
        reported && reported.delay !== null
          ? `Was ${lower(reported.delay)}`
          : "No current delay",
      tone: "secondary",
      detail: reported
        ? `Last report: ${reported.event?.toLowerCase()} ${reported.name}${times(reported)}`
        : null,
    };

  if (position === 0 && current.event !== "Left") {
    const overdue = passed(current.time ?? current.scheduled, clock);
    if (!overdue && current.delay)
      return {
        headline: `Leaving ${lower(current.delay)}`,
        tone: delayTone(current.delay),
        detail: `Leaves ${current.name}${times(current)}`,
      };
    return {
      headline: overdue ? "Departure not reported" : "Not left yet",
      tone: "secondary",
      detail: `${overdue ? "Was due to leave" : "Leaves"} ${current.name}${times(current)}`,
    };
  }

  if (marker === "Arrived")
    return {
      headline:
        current.delay === null ? "Arrived" : `Arrived ${lower(current.delay)}`,
      tone: current.delay === null ? "secondary" : delayTone(current.delay),
      detail: `${current.name}${times(current)}`,
    };

  const overdue = current.event === "Expected" && passed(current.time, clock);
  const delay = overdue
    ? (reported?.delay ?? null)
    : (current.delay ?? reported?.delay ?? null);
  const detail =
    marker === "At station"
      ? `At ${current.name}`
      : overdue
        ? `Was due at ${current.name}${times(current)}. Nothing reported since.`
        : `Next stop ${current.name}${times(current)}`;
  if (delay === null)
    return { headline: "No delay reported", tone: "secondary", detail };
  return overdue
    ? {
        headline: `Last seen ${lower(delay)}`,
        tone: "secondary",
        detail,
      }
    : { headline: spokenDelay(delay), tone: delayTone(delay), detail };
}

// what the stop a rider asked about says, once it isn't the one in the headline
export function stationStatus(calls: Call[], station: string) {
  const call = calls.find(({ id }) => id === station);
  if (!call) return null;
  const silent = !calls.some(
    ({ event }) => event === "Left" || event === "Arrived",
  );
  if (silent && !call.delay)
    return `${call.name}: scheduled at ${call.scheduled ?? "an unknown time"}`;
  const delay =
    call.delay === null
      ? ""
      : `, ${delayStatus(call.delay).label.toLowerCase()}`;
  return `${call.name}: ${(call.event ?? "Scheduled").toLowerCase()}${times(call)}${delay}`;
}
