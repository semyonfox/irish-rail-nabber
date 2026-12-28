import AsyncStorage from "@react-native-async-storage/async-storage";
import { useEffect, useSyncExternalStore } from "react";
import { z } from "zod";

import type { Station } from "./api";

export type SavedStation = Pick<Station, "stationCode" | "stationDesc">;

const key = "saved-stations";
const schema = z.array(
  z.object({ stationCode: z.string(), stationDesc: z.string() }),
);

let saved: SavedStation[] = [];
let loading: Promise<SavedStation[]> | undefined;
let lastToggle = Promise.resolve();
const listeners = new Set<() => void>();

function set(next: SavedStation[]) {
  saved = next;
  listeners.forEach((listener) => listener());
}

export function loadSavedStations() {
  loading ??= AsyncStorage.getItem(key)
    .then((value) => {
      if (value) set(schema.parse(JSON.parse(value)));
      return saved;
    })
    // an unreadable list is the same as none, and must not stop the app opening
    .catch(() => saved);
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
