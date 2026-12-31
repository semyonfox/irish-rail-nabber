import type { Position } from "./rail-route";

export type MapPoint = {
  id: string;
  latitude: number;
  longitude: number;
  label: string;
  caption?: string;
};

export type MapStation = { id: string; name: string; position: Position };

type Viewport = {
  latitude: number;
  longitude: number;
  latitudeDelta: number;
  longitudeDelta: number;
  width: number;
  height: number;
};

export type MapTarget = { positions: Position[]; zoom?: number };

export type VehicleMapProps = {
  points: MapPoint[];
  mode: "rail" | "bus";
  selected?: MapPoint;
  onSelect: (id: string) => void;
  stations?: MapStation[];
  selectedStation?: string;
  onStation?: (id: string) => void;
  route?: { lines: Position[][]; stops: Position[] };
  // a new object moves the map, so it stays where the rider left it otherwise
  target: MapTarget;
  covered: { top: number; bottom: number };
};

// fits the railway, which leaves out the empty west coast and north-east
export const wholeNetwork: MapTarget = {
  positions: [
    [-9.95, 51.8],
    [-5.85, 54.65],
  ],
};

export function bounds(
  positions: Position[],
): [west: number, south: number, east: number, north: number] {
  const longitudes = positions.map(([longitude]) => longitude);
  const latitudes = positions.map(([, latitude]) => latitude);
  return [
    Math.min(...longitudes),
    Math.min(...latitudes),
    Math.max(...longitudes),
    Math.max(...latitudes),
  ];
}

// ADR-0002
function spread(points: MapPoint[], degreesPerPixel: number) {
  const byPosition = new Map<string, MapPoint[]>();
  for (const point of points) {
    const key = `${point.latitude.toFixed(5)}:${point.longitude.toFixed(5)}`;
    const group = byPosition.get(key);
    if (group) group.push(point);
    else byPosition.set(key, [point]);
  }
  return Array.from(byPosition.values()).flatMap((same) => {
    if (same.length === 1) return same;
    const pixels = 23 / Math.sin(Math.PI / same.length);
    const radius = degreesPerPixel * pixels;
    return same.map((point, index) => {
      const angle = (2 * Math.PI * index) / same.length;
      return {
        ...point,
        latitude: point.latitude + radius * Math.sin(angle),
        longitude:
          point.longitude +
          (radius * Math.cos(angle)) /
            Math.cos((point.latitude * Math.PI) / 180),
      };
    });
  });
}

const cellSize = 56;

export function mapGroups(points: MapPoint[], view: Viewport) {
  const { latitude, longitude, latitudeDelta, longitudeDelta } = view;
  const columns = Math.max(1, Math.round(view.width / cellSize));
  const rows = Math.max(1, Math.round(view.height / cellSize));
  const degreesPerPixel = latitudeDelta / view.height;
  const south = latitude - latitudeDelta / 2;
  const west = longitude - longitudeDelta / 2;
  const groups = new Map<string, MapPoint[]>();

  for (const point of points) {
    const x = (point.longitude - west) / longitudeDelta;
    const y = (point.latitude - south) / latitudeDelta;
    if (x < 0 || x > 1 || y < 0 || y > 1) continue;
    const cell = `cell:${Math.floor(x * columns)}:${Math.floor(y * rows)}`;
    const group = groups.get(cell);
    if (group) group.push(point);
    else groups.set(cell, [point]);
  }

  // close in, every vehicle gets its own pin. spread across the whole view,
  // not per cell, so coincident pins either side of a cell edge still fan out
  if (degreesPerPixel < 0.00004) {
    return spread(Array.from(groups.values()).flat(), degreesPerPixel).map(
      (point) => ({ ...point, key: point.id, count: 1 }),
    );
  }

  return Array.from(groups).flatMap(([cell, group]) => {
    if (group.length === 1) {
      return group.map((point) => ({ ...point, key: point.id, count: 1 }));
    }
    // key clusters by grid cell so they don't remount when vehicles reorder
    const first = group[0];
    return [
      {
        ...first,
        key: cell,
        latitude:
          group.reduce((sum, point) => sum + point.latitude, 0) / group.length,
        longitude:
          group.reduce((sum, point) => sum + point.longitude, 0) / group.length,
        count: group.length,
      },
    ];
  });
}
