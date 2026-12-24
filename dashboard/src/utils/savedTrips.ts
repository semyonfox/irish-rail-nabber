import { validTime, type Trip } from "./trip";

const storageKey = "traein-trips";

export type SavedTrip = Trip & { arriveBy?: string; returnBy?: string };

function isTrip(value: unknown): value is SavedTrip {
  return (
    typeof value === "object" &&
    value !== null &&
    "from" in value &&
    typeof value.from === "string" &&
    value.from.trim() !== "" &&
    "to" in value &&
    typeof value.to === "string" &&
    value.to.trim() !== "" &&
    value.from !== value.to &&
    (!("arriveBy" in value) || validTime(value.arriveBy)) &&
    (!("returnBy" in value) || validTime(value.returnBy))
  );
}

export function readTrips(): SavedTrip[] {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(storageKey) ?? "[]");
    return Array.isArray(saved) ? saved.filter(isTrip) : [];
  } catch {
    return [];
  }
}

export function writeTrips(trips: SavedTrip[]) {
  try {
    localStorage.setItem(storageKey, JSON.stringify(trips));
    return true;
  } catch {
    return false;
  }
}

export function tripParams({ from, to }: Trip, arriveBy?: string) {
  return new URLSearchParams(arriveBy ? { from, to, arriveBy } : { from, to });
}

export function savedParams(route: Trip, saved: SavedTrip[]) {
  for (const trip of saved) {
    if (trip.from === route.from && trip.to === route.to) return tripParams(route, trip.arriveBy);
    if (trip.from === route.to && trip.to === route.from) return tripParams(route, trip.returnBy);
  }
  return tripParams(route);
}
