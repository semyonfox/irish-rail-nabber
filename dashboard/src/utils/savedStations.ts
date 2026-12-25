import type { Mode } from "./paths";

const storageKeys = { rail: "traein-stations", bus: "traein-bus-stops" };

export type SavedStation = { stationCode: string; stationDesc: string };

function isStation(value: unknown): value is SavedStation {
  return (
    typeof value === "object" &&
    value !== null &&
    "stationCode" in value &&
    typeof value.stationCode === "string" &&
    "stationDesc" in value &&
    typeof value.stationDesc === "string"
  );
}

export function readStations(mode: Mode = "rail"): SavedStation[] {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(storageKeys[mode]) ?? "[]");
    return Array.isArray(saved) ? saved.filter(isStation) : [];
  } catch {
    return [];
  }
}

export function toggleStation({ stationCode, stationDesc }: SavedStation, mode: Mode = "rail") {
  const saved = readStations(mode);
  const others = saved.filter((item) => item.stationCode !== stationCode);
  const next = others.length < saved.length ? others : [...saved, { stationCode, stationDesc }];
  try {
    localStorage.setItem(storageKeys[mode], JSON.stringify(next));
    return true;
  } catch {
    return false;
  }
}
