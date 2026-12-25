import { dublinTime, type TripTrain } from "./api";
import { delayStatus, type DelayStatus } from "./delay";

const calendar = new Intl.DateTimeFormat("en-IE", {
  timeZone: "Europe/Dublin",
  day: "numeric",
  month: "short",
  year: "numeric",
});

const fullDay = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Europe/Dublin",
  weekday: "long",
  day: "numeric",
  month: "long",
});

export function dublinHour(now: number) {
  return Number(dublinTime.format(now).slice(0, 2)) % 24;
}

export function returnDirection(now: number) {
  return dublinHour(now) >= 13;
}

export function dayLabel(instant: string, now: number) {
  const day = calendar.format(Date.parse(instant));
  if (day === calendar.format(now)) return "";
  const tomorrowNoon = now + (36 - dublinHour(now)) * 3_600_000;
  return day === calendar.format(tomorrowNoon)
    ? "Tomorrow"
    : fullDay.format(Date.parse(instant));
}

export function tripTime(instant: string, now: number, departureDay = "") {
  const day = dayLabel(instant, now);
  return [day !== departureDay && day, dublinTime.format(Date.parse(instant))]
    .filter(Boolean)
    .join(" ");
}

export function countdown(instant: string, now: number) {
  if (dayLabel(instant, now)) return "";
  const minutes = Math.ceil((Date.parse(instant) - now) / 60_000);
  return minutes > 0 ? `in ${minutes} min` : "due now";
}

export function nextDayNotice(instant: string, now: number) {
  const day = dayLabel(instant, now);
  if (!day) return null;
  return day === "Tomorrow"
    ? "No more trains today. The next one runs tomorrow."
    : `No more trains today. The next one is on ${day}.`;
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
      (train.state !== "CANCELLED" &&
        Date.parse(departure(train)) + 60_000 <= now);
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
      ? dayLabel(departure(next), now) !== ""
      : trains.length > 0,
  };
}

// irish rail stops reporting after park west, so an overdue train looks stuck there
export function heustonNotice(train: TripTrain, to: string, now: number) {
  const point = train.lastLocation
    ?.trim()
    .replace(/^(?:departed|arrived|passed)(?: at)? /i, "");
  if (
    to === "HSTON" &&
    (train.state === "LIVE" || train.state === "DEPARTED") &&
    train.expectedArrival &&
    Date.parse(train.expectedArrival) < now &&
    point &&
    /^Park West(?: (?:and|&) Cherry Orchard)?$/i.test(point)
  )
    return "Last reported at Park West. Arrival at Heuston unconfirmed.";
  return null;
}

export function tripStatus(
  train: TripTrain,
  stale: boolean,
  now: number,
): DelayStatus {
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
      label:
        (arrived ? "Arrived" : "Left") +
        (actual ? ` at ${tripTime(actual, now)}` : ""),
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
  if (delay === 0) {
    if (stale) return { label: "Live time out of date", tone: "warn" };
    if (!train.tracked)
      return { label: "No delay reported", tone: "secondary" };
  }
  const status = delayStatus(delay);
  return stale
    ? { label: `Last report: ${status.label}`, tone: "warn" }
    : status;
}

// the website's shareText says the same
export function shareText(
  service: Pick<TripTrain, "scheduledDeparture" | "scheduledArrival">,
  expectedArrival: string | null,
  vehicle: "train" | "bus",
  to: string,
  now: number,
) {
  const arrives = expectedArrival ?? service.scheduledArrival;
  const day = dayLabel(arrives, now);
  const when = day === "Tomorrow" ? "tomorrow " : day && `on ${day} `;
  const time = dublinTime.format(Date.parse(arrives));
  const left = dublinTime.format(Date.parse(service.scheduledDeparture));
  const unsure = expectedArrival ? "" : " if it runs to time";
  return `I'll be there ${when}about ${time}${unsure}. I'm getting the ${left} ${vehicle} to ${to}.`;
}

export const days = {
  WEEKDAY: "weekdays",
  SATURDAY: "Saturdays",
  SUNDAY: "Sundays",
};

export function usualRecord(usual: TripTrain["usual"], later: boolean) {
  if (later && (!usual || usual.over10 * 4 < usual.runs)) return null;
  return usual
    ? `Over 10 min late on ${usual.over10} of its last ${usual.runs} ${days[usual.dayKind]}`
    : "Too few recorded arrivals to compare";
}
