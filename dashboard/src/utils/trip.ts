import { busEstimate } from "./tripBus";
import type { TripBus, TripTrain } from "../graphql/trip";
import { delayLabel, delayTone, shortDelay } from "./format";

const timeZone = "Europe/Dublin";
const clock = new Intl.DateTimeFormat("en-IE", {
  timeZone,
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});
const dublinCalendar = new Intl.DateTimeFormat("en-CA", { timeZone });
const shortDate = new Intl.DateTimeFormat("en-IE", { timeZone, day: "numeric", month: "short" });

const fullDate = new Intl.DateTimeFormat("en-GB", {
  timeZone,
  weekday: "long",
  day: "numeric",
  month: "long",
});

export function tripTime(instant: string) {
  return clock.format(Date.parse(instant));
}

export function dublinDay(at: number) {
  return dublinCalendar.format(at);
}

function clockGap(time: string, from: string) {
  const minutes = (value: string) => Number(value.slice(0, 2)) * 60 + Number(value.slice(3, 5));
  const gap = minutes(time) - minutes(from);
  return gap < -720 ? gap + 1440 : gap > 720 ? gap - 1440 : gap;
}

export function minutesUntil(time: string, now: number) {
  return clockGap(time, clock.format(now));
}

// ADR-0005
export function minutesToStop(
  stop: { scheduled: string | null; time: string | null },
  day: string | null | undefined,
  origin: string | null | undefined,
  now: number,
): number[] {
  const scheduled = stop.scheduled ?? stop.time;
  const time = stop.time ?? scheduled;
  if (!day || !scheduled || !time) return [];
  const smallHours = scheduled < "06:00";
  if (smallHours && (!origin || (origin < "06:00" && scheduled < origin))) return [];
  const nextDay = smallHours && origin && origin >= "06:00" ? 1440 : 0;
  const local =
    wholeMinutes(Date.parse(`${day}T${scheduled}:00Z`)) + nextDay + clockGap(time, scheduled);
  return [local - 60, local]
    .filter((minute) => clock.format(minute * 60_000) === time)
    .map((minute) => minute - wholeMinutes(now));
}

export function wholeMinutes(at: number) {
  return Math.floor(at / 60_000);
}

export function validTime(value: unknown): value is string {
  return typeof value === "string" && /^([01]\d|2[0-3]):[0-5]\d$/.test(value);
}

export function arrivalDeadline(time: string, now: number) {
  if (!validTime(time)) return undefined;
  const today = Date.parse(`${dublinCalendar.format(now)}T${time}:00Z`);
  const hour = 3_600_000;
  const day = 24 * hour;
  const cutoff = now - 3 * hour;
  for (const local of [today - day, today, today + day]) {
    const candidates = [local - hour, local].filter((at) => clock.format(at) === time);
    if (!candidates.length && (local > today || (local === today && time > clock.format(now))))
      return undefined;
    const next = candidates.find((at) => at >= cutoff);
    if (next !== undefined) return new Date(next).toISOString();
  }
}

export function dayLabel(instant: string, now: number) {
  const day = Date.parse(dublinCalendar.format(Date.parse(instant)));
  const today = Date.parse(dublinCalendar.format(now));
  if (day === today) return "Today";
  if (day - today === 86_400_000) return "Tomorrow";
  return shortDate.format(Date.parse(instant));
}

export function nextDayNotice(instant: string, now: number) {
  const day = dayLabel(instant, now);
  if (day === "Today") return null;
  if (day === "Tomorrow") return "No more trains today. The next one runs tomorrow.";
  return `No more trains today. The next one is on ${fullDate.format(Date.parse(instant))}.`;
}

export function reportAge(instant: string, now: number) {
  const minutes = Math.floor((now - Date.parse(instant)) / 60_000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  const day = dayLabel(instant, now);
  return `${day === "Today" ? "" : day + " "}${tripTime(instant)}`;
}

export function nextDepartureLabel(instant: string, now: number, stale: boolean) {
  const day = dayLabel(instant, now);
  if (stale || day !== "Today") return day;
  const minutes = Math.ceil((Date.parse(instant) - now) / 60_000);
  return minutes > 0 ? `in ${minutes} min` : "due now";
}

// the app's shareText says the same
export function shareText(service: Service, to: string, now: number) {
  const bus = "tripId" in service;
  const expected = bus ? busEstimate(service, "arrival", now) : service.expectedArrival;
  const arrives = expected ?? service.scheduledArrival;
  const day = dayLabel(arrives, now);
  const when =
    day === "Today"
      ? ""
      : day === "Tomorrow"
        ? "tomorrow "
        : `on ${fullDate.format(Date.parse(arrives))} `;
  const unsure = expected ? "" : " if it runs to time";
  const left = tripTime(service.scheduledDeparture);
  return `I'll be there ${when}about ${tripTime(arrives)}${unsure}. I'm getting the ${left} ${bus ? "bus" : "train"} to ${to}.`;
}

export type Trip = { from: string; to: string };

export function reverse({ from, to }: Trip) {
  return { from: to, to: from };
}

export function defaultDirection(trip: Trip, now: number) {
  return clock.format(now) < "13:00" ? trip : reverse(trip);
}

type Service = TripTrain | TripBus;

export function departure(service: Service, now: number) {
  if ("tripId" in service)
    return busEstimate(service, "departure", now) ?? service.scheduledDeparture;
  if (service.state === "CANCELLED") return service.scheduledDeparture;
  return service.expectedDeparture ?? service.scheduledDeparture;
}

export function tripBoard(services: Service[], now: number) {
  const upcoming: Service[] = [];
  const recent: Service[] = [];
  for (const service of services) {
    if (
      service.state === "DEPARTED" ||
      service.state === "ARRIVED" ||
      (service.state !== "CANCELLED" && Date.parse(departure(service, now)) + 60_000 <= now)
    ) {
      recent.push(service);
    } else {
      upcoming.push(service);
    }
  }
  upcoming.sort((a, b) => Date.parse(departure(a, now)) - Date.parse(departure(b, now)));
  const index = upcoming.findIndex((service) => service.state !== "CANCELLED");
  if (index < 0) return { cancellations: upcoming, next: undefined, later: [], recent };
  return {
    cancellations: upcoming.slice(0, index),
    next: upcoming[index],
    later: upcoming.slice(index + 1),
    recent,
  };
}

export function heustonNotice(
  train: TripTrain,
  to: string,
  now: number,
  location = train.lastLocation,
) {
  const point = location?.trim().replace(/^(?:departed|arrived|passed)(?: at)? /i, "");
  if (
    to === "HSTON" &&
    (train.state === "LIVE" || train.state === "DEPARTED") &&
    train.expectedArrival &&
    Date.parse(train.expectedArrival) < now &&
    point &&
    /^(?:PWESF|CHORC|Park West(?: (?:and|&) Cherry Orchard)?)$/i.test(point)
  )
    return "Last reported at Park West. Arrival at Heuston unconfirmed.";
  return null;
}

export function trainStatus(train: TripTrain, stale: boolean) {
  switch (train.state) {
    case "CANCELLED":
      return { label: "Cancelled", tone: "bad" };
    case "ARRIVED":
      return {
        label: train.expectedArrival ? `Arrived at ${tripTime(train.expectedArrival)}` : "Arrived",
        tone: "neutral",
      };
    case "DEPARTED":
      return {
        label: train.expectedDeparture ? `Left at ${tripTime(train.expectedDeparture)}` : "Left",
        tone: "neutral",
      };
  }
  const delay = train.departureDelayMinutes;
  if (!train.expectedDeparture || delay === null || (delay === 0 && !train.expectedArrival)) {
    return { label: "No live time yet", tone: "muted" };
  }
  if (stale) {
    return {
      label: delay === 0 ? "Live time out of date" : `Last reported ${delayLabel(delay)}`,
      tone: "warn",
    };
  }
  if (delay === 0 && !train.tracked) return { label: "No delay reported", tone: "neutral" };
  return { label: shortDelay(delay), spoken: delayLabel(delay), tone: delayTone(delay) };
}
