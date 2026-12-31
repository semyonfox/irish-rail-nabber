import type { AlertDevice, TripAlert } from "../graphql/alerts";
import { tripTime } from "./trip";

export type AlertSettings = Pick<TripAlert, "days" | "startsAt" | "endsAt" | "minDelayMinutes">;

export const dayNames = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

const minutes = (time: string) => Number(time.slice(0, 2)) * 60 + Number(time.slice(3));
const clock = (value: number) =>
  [Math.floor(value / 60) % 24, value % 60].map((part) => String(part).padStart(2, "0")).join(":");

type Times = Pick<AlertSettings, "startsAt" | "endsAt">;

export function suggestedDays(departure: string, { startsAt, endsAt }: Times) {
  const weekday = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Europe/Dublin",
    weekday: "short",
  }).format(Date.parse(departure));
  const day = dayNames.indexOf(weekday) + 1;
  const days = day > 5 ? [day] : [1, 2, 3, 4, 5];
  const overnight = startsAt >= endsAt && tripTime(departure) < endsAt;
  return overnight ? days.map((d) => (d === 1 ? 7 : d - 1)).sort((a, b) => a - b) : days;
}

export function defaultSettings(departure: string | undefined): AlertSettings {
  if (!departure)
    return { days: [1, 2, 3, 4, 5], startsAt: "07:00", endsAt: "09:00", minDelayMinutes: 10 };
  const start = Math.floor(minutes(tripTime(departure)) / 30) * 30 + 1440 - 30;
  const times = { startsAt: clock(start), endsAt: clock(start + 120) };
  return { days: suggestedDays(departure, times), ...times, minDelayMinutes: 10 };
}

export function daySummary(days: number[]) {
  const sorted = days.toSorted((a, b) => a - b);
  const list = sorted.join("");
  if (list === "1234567") return "Every day";
  if (list === "12345") return "Mon to Fri";
  if (list === "67") return "Sat and Sun";
  return sorted.map((day) => dayNames[day - 1]).join(", ");
}

export function insideQuietHours(
  { startsAt, endsAt }: Times,
  { quietStartsAt, quietEndsAt }: Pick<AlertDevice, "quietStartsAt" | "quietEndsAt">,
) {
  const length = (from: string, to: string) => (minutes(to) - minutes(from) + 1440) % 1440;
  return (
    length(quietStartsAt, startsAt) + length(startsAt, endsAt) <= length(quietStartsAt, quietEndsAt)
  );
}
