import { loadSavedTrips } from "../src/saved-trips";
import { loadSavedStations } from "../src/saved-stations";

const isHome = (path: string) => /^([a-z][\w.+-]*:)?\/*$/i.test(path);

export async function redirectSystemPath({
  path,
  initial,
}: {
  path: string;
  initial: boolean;
}) {
  if (!initial || !isHome(path)) return path;
  if ((await loadSavedTrips()).length) return path;
  return (await loadSavedStations()).length ? "/stations" : path;
}
