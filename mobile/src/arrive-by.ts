import { dublinTime, type TripTrain } from "./api";
import { dayLabel, days, dublinHour, tripTime } from "./trip";

export function parseTime(value: string) {
  const match = /^([01]?\d|2[0-3]):?([0-5]\d)$/.exec(value.trim());
  return match ? `${match[1].padStart(2, "0")}:${match[2]}` : null;
}

const hour = 3_600_000;
const day = 24 * hour;

export function deadlineFor(time: string | undefined, now: number) {
  if (!time) return null;
  const offset = (dublinHour(now) - new Date(now).getUTCHours() + 24) % 24;
  const midnight = Math.floor((now + offset * hour) / day) * day;
  const wallTime =
    midnight + Number(time.slice(0, 2)) * hour + Number(time.slice(3)) * 60_000;
  for (const date of [wallTime - day, wallTime, wallTime + day]) {
    const matches = [date - hour, date].filter(
      (at) => dublinTime.format(at) === time,
    );
    const deadline = matches.find((at) => at >= now) ?? matches.at(-1);
    if (deadline !== undefined && deadline >= now - 3 * hour)
      return new Date(deadline).toISOString();
    if (date === wallTime && !matches.length && time > dublinTime.format(now))
      return null;
  }
  return null;
}

function verdict(inTime: number, runs: number) {
  const share = inTime / runs;
  if (share >= 0.95) return "Very likely in time";
  if (share >= 0.75) return "Probably in time";
  if (share >= 0.4) return "Could go either way";
  return "Probably late";
}

export function assessment(
  train: TripTrain,
  deadline: string | null,
  stale: boolean,
  headline = false,
) {
  const result = train.arriveBy;
  if (
    !deadline ||
    Date.parse(train.scheduledArrival) < Date.parse(deadline) - 6 * hour ||
    train.state === "CANCELLED" ||
    train.state === "ARRIVED"
  )
    return null;
  if (!result)
    return headline && !stale
      ? { label: "Not enough runs to judge", count: null }
      : null;
  const { inTime, runs, basis } = result;
  if (stale && basis === "LIVE") return null;
  const count =
    basis === "LIVE"
      ? `In time on ${inTime} of ${runs} similar runs`
      : `In time on ${inTime} of its last ${runs} ${train.usual ? days[train.usual.dayKind] : "runs"}`;
  if (basis === "USUAL") {
    if (
      train.expectedArrival &&
      Date.parse(train.expectedArrival) > Date.parse(deadline)
    )
      return { label: "Expected after your deadline", count };
    if (
      (train.departureDelayMinutes ?? 0) > 5 ||
      (train.arrivalDelayMinutes ?? 0) > 5
    )
      return { label: "Already running late", count };
  }
  return { label: verdict(inTime, runs), count };
}

export function arrivalText(
  train: TripTrain,
  now: number,
  departureDay: string,
  mode: "range" | "stale" | "estimate",
) {
  if (train.state === "CANCELLED" || train.state === "ARRIVED") return null;
  if (mode === "range" && train.arrivalRange) {
    const { earliest, latest, runs } = train.arrivalRange;
    return `Likely ${tripTime(earliest, now, departureDay)} to ${tripTime(latest, now, dayLabel(earliest, now))} · ${runs} similar runs`;
  }
  const time = tripTime(
    train.expectedArrival ?? train.scheduledArrival,
    now,
    departureDay,
  );
  if (!train.expectedArrival) return `Irish Rail timetable: ${time}`;
  return mode === "stale"
    ? `Irish Rail’s last estimate: ${time}`
    : `Irish Rail expects ${time}`;
}
