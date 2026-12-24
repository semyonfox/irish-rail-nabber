import type { AlertDevice, TripAlert } from "../graphql/alerts";
import { tripTime } from "./trip";

export type AlertSettings = Pick<TripAlert, "days" | "startsAt" | "endsAt" | "minDelayMinutes">;

export const dayNames = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

const minutes = (time: string) => Number(time.slice(0, 2)) * 60 + Number(time.slice(3));
const clock = (value: number) =>
  [Math.floor(value / 60) % 24, value % 60]
    .map((part) => String(part).padStart(2, "0"))
    .join(":");

export function defaultSettings(departure: string | undefined): AlertSettings {
  const settings = { days: [1, 2, 3, 4, 5], minDelayMinutes: 10 };
  if (!departure) return { ...settings, startsAt: "07:00", endsAt: "09:00" };
  const weekday = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Europe/Dublin",
    weekday: "short",
  }).format(Date.parse(departure));
  const day = dayNames.indexOf(weekday) + 1;
  const start = Math.floor(minutes(tripTime(departure)) / 30) * 30 + 1440 - 30;
  return {
    ...settings,
    days: day > 5 ? [day] : settings.days,
    startsAt: clock(start),
    endsAt: clock(start + 120),
  };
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
  { startsAt, endsAt }: Pick<AlertSettings, "startsAt" | "endsAt">,
  { quietStartsAt, quietEndsAt }: Pick<AlertDevice, "quietStartsAt" | "quietEndsAt">,
) {
  const length = (from: string, to: string) => (minutes(to) - minutes(from) + 1440) % 1440;
  return (
    length(quietStartsAt, startsAt) + length(startsAt, endsAt) <=
    length(quietStartsAt, quietEndsAt)
  );
}
