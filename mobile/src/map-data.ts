export type MapPoint = {
  id: string;
  latitude: number;
  longitude: number;
  label: string;
  detail: string;
};

export type Viewport = {
  latitude: number;
  longitude: number;
  latitudeDelta: number;
  longitudeDelta: number;
};

export type VehicleMapProps = {
  points: MapPoint[];
  mode: "rail" | "bus";
  onSelect: (id: string) => void;
};

export const ireland: Viewport = {
  latitude: 53.45,
  longitude: -8,
  latitudeDelta: 4.2,
  longitudeDelta: 6.2,
};

// ADR-0002
const MIN_MAP_HEIGHT = 320;
const DEG_TO_RAD = Math.PI / 180;
const TWO_PI = 2 * Math.PI;

export type MapGroup = MapPoint & {
  key: string;
  count: number;
};

type ClusterCell = {
  cx: number;
  cy: number;
  first: MapPoint;
  latSum: number;
  lngSum: number;
  count: number;
};

function spread(points: MapPoint[], latitudeDelta: number): MapGroup[] {
  const byPosition = new Map<number, MapPoint[]>();
  for (let i = 0; i < points.length; i += 1) {
    const point = points[i];
    const key =
      (Math.round(point.latitude * 1e5) + 9_000_000) * 36_000_001 +
      (Math.round(point.longitude * 1e5) + 18_000_000);
    const bucket = byPosition.get(key);
    if (bucket) bucket.push(point);
    else byPosition.set(key, [point]);
  }
  const result: MapGroup[] = [];
  for (const same of byPosition.values()) {
    if (same.length === 1) {
      const point = same[0];
      result.push({ ...point, key: point.id, count: 1 });
      continue;
    }
    const pixels = 23 / Math.sin(Math.PI / same.length);
    const radius = (latitudeDelta * pixels) / MIN_MAP_HEIGHT;
    const step = TWO_PI / same.length;
    for (let index = 0; index < same.length; index += 1) {
      const point = same[index];
      const angle = step * index;
      result.push({
        ...point,
        key: point.id,
        count: 1,
        latitude: point.latitude + radius * Math.sin(angle),
        longitude:
          point.longitude +
          (radius * Math.cos(angle)) / Math.cos(point.latitude * DEG_TO_RAD),
      });
    }
  }
  return result;
}

export function mapGroups(points: MapPoint[], view: Viewport): MapGroup[] {
  const { latitude, longitude, latitudeDelta, longitudeDelta } = view;
  if (points.length === 0 || latitudeDelta <= 0 || longitudeDelta <= 0) {
    return [];
  }
  const south = latitude - latitudeDelta / 2;
  const west = longitude - longitudeDelta / 2;
  const invLng = 1 / longitudeDelta;
  const invLat = 1 / latitudeDelta;

  // close in, every vehicle gets its own pin. spread across the whole view,
  // not per cell, so coincident pins either side of a cell edge still fan out
  if (latitudeDelta < 0.012) {
    const visible: MapPoint[] = [];
    for (let i = 0; i < points.length; i += 1) {
      const point = points[i];
      const x = (point.longitude - west) * invLng;
      const y = (point.latitude - south) * invLat;
      if (x < 0 || x > 1 || y < 0 || y > 1) continue;
      visible.push(point);
    }
    return spread(visible, latitudeDelta);
  }

  const cells = new Array<ClusterCell | undefined>(81);
  const occupied: ClusterCell[] = [];

  for (let i = 0; i < points.length; i += 1) {
    const point = points[i];
    const x = (point.longitude - west) * invLng;
    const y = (point.latitude - south) * invLat;
    if (x < 0 || x > 1 || y < 0 || y > 1) continue;
    const cx = Math.floor(x * 8);
    const cy = Math.floor(y * 8);
    const idx = cx * 9 + cy;
    const existing = cells[idx];
    if (existing) {
      existing.latSum += point.latitude;
      existing.lngSum += point.longitude;
      existing.count += 1;
    } else {
      const cell: ClusterCell = {
        cx,
        cy,
        first: point,
        latSum: point.latitude,
        lngSum: point.longitude,
        count: 1,
      };
      cells[idx] = cell;
      occupied.push(cell);
    }
  }

  const result: MapGroup[] = new Array(occupied.length);
  for (let i = 0; i < occupied.length; i += 1) {
    const cell = occupied[i];
    if (cell.count === 1) {
      result[i] = { ...cell.first, key: cell.first.id, count: 1 };
    } else {
      // key clusters by grid cell so they don't remount when vehicles reorder
      result[i] = {
        ...cell.first,
        key: `cell:${cell.cx}:${cell.cy}`,
        latitude: cell.latSum / cell.count,
        longitude: cell.lngSum / cell.count,
        count: cell.count,
      };
    }
  }
  return result;
}
