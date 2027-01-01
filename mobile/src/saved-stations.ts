import AsyncStorage from "@react-native-async-storage/async-storage";
import { useEffect, useSyncExternalStore } from "react";
import { z } from "zod";

import type { Station } from "./api";
import { loadSavedList } from "./saved-trips";

export type SavedStation = Pick<Station, "stationCode" | "stationDesc">;

const key = "saved-stations";
const schema = z.object({ stationCode: z.string(), stationDesc: z.string() });

let saved: SavedStation[] = [];
let loading: Promise<SavedStation[]> | undefined;
let lastToggle = Promise.resolve();
const listeners = new Set<() => void>();

function set(next: SavedStation[]) {
  saved = next;
  listeners.forEach((listener) => listener());
}

export function loadSavedStations() {
  // losing good entries here would overwrite them on the next save
  loading ??= loadSavedList(key, schema).then((items) => {
    set(items);
    return items;
  });
  return loading;
}

// one at a time, so a failed save can't undo a later one or be stored by it
export function toggleSavedStation(station: SavedStation) {
  lastToggle = lastToggle.then(() => toggle(station));
  return lastToggle;
}

async function toggle({ stationCode, stationDesc }: SavedStation) {
  await loadSavedStations();
  const before = saved;
  const others = before.filter((item) => item.stationCode !== stationCode);
  set(
    others.length < before.length
      ? others
      : [...before, { stationCode, stationDesc }],
  );
  try {
    await AsyncStorage.setItem(key, JSON.stringify(saved));
  } catch {
    set(before);
  }
}

export function useSavedStations() {
  useEffect(() => void loadSavedStations(), []);
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => saved,
    () => saved,
  );
}
