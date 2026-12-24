import AsyncStorage from "@react-native-async-storage/async-storage";
import { z } from "zod";

const key = "saved-trips";
const station = z.object({
  stationCode: z.string().trim().min(1),
  stationDesc: z.string().trim().min(1),
});
const time = z.iso.time({ precision: -1 }).optional().catch(undefined);
const schema = z.array(
  z
    .object({ from: station, to: station, arriveBy: time, returnBy: time })
    .refine(({ from, to }) => from.stationCode !== to.stationCode),
);

export type Trip = z.infer<typeof schema>[number];

export function reverse({ from, to, arriveBy, returnBy }: Trip): Trip {
  return { from: to, to: from, arriveBy: returnBy, returnBy: arriveBy };
}

export function tripKey({ from, to }: Trip) {
  return JSON.stringify([from.stationCode, to.stationCode].sort());
}

export async function loadSavedTrips(): Promise<Trip[]> {
  try {
    const value = await AsyncStorage.getItem(key);
    return value ? schema.parse(JSON.parse(value)) : [];
  } catch {
    return [];
  }
}

export function storeTrips(trips: Trip[]) {
  return AsyncStorage.setItem(key, JSON.stringify(schema.parse(trips)));
}
