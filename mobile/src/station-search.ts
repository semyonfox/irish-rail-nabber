import type { Station } from "./api";

export type StationIndex = {
  all: Station[];
  entries: { station: Station; haystack: string }[];
};

const stationCollator = new Intl.Collator("en-IE");

export function indexStations(stations: readonly Station[]): StationIndex {
  const all = [...stations].sort((a, b) =>
    stationCollator.compare(a.stationDesc, b.stationDesc),
  );
  const entries = all.map((station) => ({
    station,
    haystack: `${station.stationDesc} ${station.stationCode}`.toLocaleLowerCase(
      "en-IE",
    ),
  }));
  return { all, entries };
}

export function filterStations(index: StationIndex, needle: string): Station[] {
  if (!needle) return index.all;
  const matches: Station[] = [];
  for (let i = 0; i < index.entries.length; i += 1) {
    const entry = index.entries[i];
    if (entry.haystack.includes(needle)) matches.push(entry.station);
  }
  return matches;
}
