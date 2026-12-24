import { dublinTime, type TripTrain } from "./api";

const calendar = new Intl.DateTimeFormat("en-IE", {
  timeZone: "Europe/Dublin",
  day: "numeric",
  month: "short",
  year: "numeric",
});

function hour(now: number) {
  return Number(dublinTime.format(now).slice(0, 2)) % 24;
}

export function returnDirection(now: number) {
  return hour(now) >= 13;
}

export function dayLabel(instant: string, now: number) {
  const day = calendar.format(Date.parse(instant));
  if (day === calendar.format(now)) return "";
  const tomorrowNoon = now + (36 - hour(now)) * 3_600_000;
  return day === calendar.format(tomorrowNoon) ? "Tomorrow" : day;
}

export function tripTime(instant: string, now: number) {
  return [dayLabel(instant, now), dublinTime.format(Date.parse(instant))]
    .filter(Boolean)
    .join(" ");
}

export function departure(train: TripTrain) {
  return train.state === "CANCELLED"
    ? train.scheduledDeparture
    : (train.expectedDeparture ?? train.scheduledDeparture);
}

export function orderTrains(trains: TripTrain[], now: number) {
  const upcoming: TripTrain[] = [];
  const earlier: TripTrain[] = [];
  for (const train of trains) {
    const gone =
      train.state === "DEPARTED" ||
      train.state === "ARRIVED" ||
      (train.state !== "CANCELLED" && Date.parse(departure(train)) < now);
    (gone ? earlier : upcoming).push(train);
  }
  upcoming.sort((a, b) => Date.parse(departure(a)) - Date.parse(departure(b)));
  const next = upcoming.find((train) => train.state !== "CANCELLED");
  const split = next ? upcoming.indexOf(next) + 1 : upcoming.length;
  return {
    headline: upcoming.slice(0, split),
    later: upcoming.slice(split),
    earlier,
    next,
    noMoreToday: next
      ? dayLabel(departure(next), now) === "Tomorrow"
      : trains.length > 0,
  };
}

export function tripStatus(
  train: TripTrain,
  stale: boolean,
  now: number,
): {
  label: string;
  tone: "secondary" | "ok" | "warn" | "bad";
} {
  const {
    state,
    expectedDeparture,
    expectedArrival,
    departureDelayMinutes: delay,
  } = train;
  if (state === "CANCELLED") return { label: "Cancelled", tone: "bad" };
  if (state === "ARRIVED" || state === "DEPARTED") {
    const arrived = state === "ARRIVED";
    const actual = arrived ? expectedArrival : expectedDeparture;
    return {
      label: [arrived ? "Arrived" : "Left", actual && tripTime(actual, now)]
        .filter(Boolean)
        .join(" "),
      tone: "secondary",
    };
  }
  if (
    state === "SCHEDULED" ||
    !expectedDeparture ||
    delay === null ||
    (!expectedArrival && delay === 0)
  )
    return { label: "No live time yet", tone: "secondary" };
  if (delay !== 0) {
    const amount = Math.abs(delay);
    return {
      label: `${stale ? "Last report: " : ""}${amount} min ${delay > 0 ? "late" : "early"}`,
      tone: delay >= 15 ? "bad" : "warn",
    };
  }
  if (stale) return { label: "Live time out of date", tone: "secondary" };
  return { label: "On time", tone: "ok" };
}

const days = { WEEKDAY: "weekdays", SATURDAY: "Saturdays", SUNDAY: "Sundays" };

export function usualRecord(usual: TripTrain["usual"]) {
  return usual
    ? `Over 10 min late on ${usual.over10} of its last ${usual.runs} ${days[usual.dayKind]}`
    : "Too few recorded arrivals to compare";
}
