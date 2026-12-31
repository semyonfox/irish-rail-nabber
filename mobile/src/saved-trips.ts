import AsyncStorage from "@react-native-async-storage/async-storage";
import { z } from "zod";

const key = "saved-trips";
const station = z.object({
  stationCode: z.string().trim().min(1),
  stationDesc: z.string().trim().min(1),
});
const time = z.iso.time({ precision: -1 }).optional().catch(undefined);
const rail = z
  .object({
    mode: z.literal("rail").optional(),
    from: station,
    to: station,
    arriveBy: time,
    returnBy: time,
  })
  .refine(({ from, to }) => from.stationCode !== to.stationCode);

const stop = z.object({
  stopId: z.string().min(1),
  stopName: z.string().nullable(),
  stopCode: z.string().nullable(),
});
const bus = z
  .object({ mode: z.literal("bus"), from: stop, to: stop })
  .refine(({ from, to }) => from.stopId !== to.stopId);

const schema = z.array(z.union([rail, bus]));

export type Trip = z.infer<typeof schema>[number];
type RailTrip = z.infer<typeof rail>;

export function reverse(trip: RailTrip): RailTrip {
  const { from, to, arriveBy, returnBy } = trip;
  return {
    ...trip,
    from: to,
    to: from,
    arriveBy: returnBy,
    returnBy: arriveBy,
  };
}

export function tripKey(trip: Trip) {
  return trip.mode === "bus"
    ? JSON.stringify(["bus", trip.from.stopId, trip.to.stopId])
    : JSON.stringify([trip.from.stationCode, trip.to.stationCode].sort());
}

export async function loadSavedList<T>(key: string, item: z.ZodType<T>) {
  try {
    const value = await AsyncStorage.getItem(key);
    const saved: unknown = value ? JSON.parse(value) : [];
    if (!Array.isArray(saved)) return [];
    return saved.flatMap((entry: unknown) => {
      const parsed = item.safeParse(entry);
      return parsed.success ? [parsed.data] : [];
    });
  } catch {
    return [];
  }
}

export const loadSavedTrips = () => loadSavedList(key, schema.element);

export function storeTrips(trips: Trip[]) {
  return AsyncStorage.setItem(key, JSON.stringify(schema.parse(trips)));
}
