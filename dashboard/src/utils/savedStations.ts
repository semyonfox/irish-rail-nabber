const storageKey = "traein-stations";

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

export function readStations(): SavedStation[] {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(storageKey) ?? "[]");
    return Array.isArray(saved) ? saved.filter(isStation) : [];
  } catch {
    return [];
  }
}

export function toggleStation({ stationCode, stationDesc }: SavedStation) {
  const saved = readStations();
  const others = saved.filter((item) => item.stationCode !== stationCode);
  const next = others.length < saved.length ? others : [...saved, { stationCode, stationDesc }];
  try {
    localStorage.setItem(storageKey, JSON.stringify(next));
    return true;
  } catch {
    return false;
  }
}
