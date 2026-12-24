import type { Trip } from "./trip";

const storageKey = "traein-trips";

function isTrip(value: unknown): value is Trip {
  return (
    typeof value === "object" &&
    value !== null &&
    "from" in value &&
    typeof value.from === "string" &&
    value.from.trim() !== "" &&
    "to" in value &&
    typeof value.to === "string" &&
    value.to.trim() !== "" &&
    value.from !== value.to
  );
}

export function readTrips(): Trip[] {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(storageKey) ?? "[]");
    return Array.isArray(saved) ? saved.filter(isTrip) : [];
  } catch {
    return [];
  }
}

export function writeTrips(trips: Trip[]) {
  try {
    localStorage.setItem(storageKey, JSON.stringify(trips));
    return true;
  } catch {
    return false;
  }
}
