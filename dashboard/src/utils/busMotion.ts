import type { BusVehicle } from "./busVehicles";

type Coordinate = [number, number];

function distance(a: Coordinate, b: Coordinate) {
  const scale = Math.cos(((a[1] + b[1]) * Math.PI) / 360);
  return Math.hypot((b[0] - a[0]) * scale, b[1] - a[1]) * 111_195;
}

function project(point: Coordinate, line: Coordinate[]) {
  const scale = Math.cos((point[1] * Math.PI) / 180);
  const px = point[0];
  const py = point[1];
  let bestDistSq = Infinity;
  let bestProgress = 0;
  let bestIndex = 0;
  let bestLon = px;
  let bestLat = py;
  let progress = 0;
  for (let index = 0; index < line.length - 1; index++) {
    const a = line[index];
    const b = line[index + 1];
    const dLon = b[0] - a[0];
    const dLat = b[1] - a[1];
    const dx = dLon * scale;
    const lenSq = dx * dx + dLat * dLat;
    const length = Math.sqrt(lenSq) * 111_195;
    let fraction = lenSq === 0 ? 0 : ((px - a[0]) * scale * dx + (py - a[1]) * dLat) / lenSq;
    if (fraction < 0) fraction = 0;
    else if (fraction > 1) fraction = 1;
    const cx = a[0] + dLon * fraction;
    const cy = a[1] + dLat * fraction;
    const ex = (px - cx) * scale;
    const ey = py - cy;
    const distSq = ex * ex + ey * ey;
    if (distSq < bestDistSq) {
      bestDistSq = distSq;
      bestProgress = progress + length * fraction;
      bestIndex = index;
      bestLon = cx;
      bestLat = cy;
    }
    progress += length;
  }
  return {
    distance: Math.sqrt(bestDistSq) * 111_195,
    progress: bestProgress,
    index: bestIndex,
    coordinate: [bestLon, bestLat] as Coordinate,
  };
}

// Animate only between two reports on the same trip's exact shape. Never predict
// travel from a compass bearing or pick another direction's representative route.
export function busMotionPath(
  previous: BusVehicle | undefined,
  current: BusVehicle,
  line: Coordinate[] | undefined,
  now = Date.now(),
): Coordinate[] | null {
  if (
    !previous ||
    !line ||
    line.length < 2 ||
    !current.tripId ||
    !current.shapeId ||
    previous.tripId !== current.tripId ||
    previous.shapeId !== current.shapeId
  )
    return null;
  const before = Date.parse(previous.sourceTimestamp ?? previous.fetchedAt);
  const after = Date.parse(current.sourceTimestamp ?? current.fetchedAt);
  const elapsed = (after - before) / 1_000;
  if (
    !Number.isFinite(elapsed) ||
    elapsed <= 0 ||
    elapsed > 300 ||
    now < after ||
    now - after >= 180_000
  )
    return null;
  const from: Coordinate = [previous.longitude, previous.latitude];
  const to: Coordinate = [current.longitude, current.latitude];
  if (distance(from, to) < 2) return null;
  const start = project(from, line);
  const end = project(to, line);
  const travel = end.progress - start.progress;
  // Large offsets, backward progress and implausible jumps indicate a diversion,
  // ambiguous loop, poor GPS or a changed trip. Display the report directly.
  if (start.distance > 100 || end.distance > 100 || travel <= 0 || travel > elapsed * 40)
    return null;
  return [
    from,
    start.coordinate,
    ...line.slice(start.index + 1, end.index + 1),
    end.coordinate,
    to,
  ];
}

export function busMotionPosition(path: Coordinate[], fraction: number): Coordinate {
  if (fraction <= 0) return path[0];
  if (fraction >= 1) return path[path.length - 1];
  const segmentCount = path.length - 1;
  let total = 0;
  for (let index = 0; index < segmentCount; index++) {
    total += distance(path[index], path[index + 1]);
  }
  let remaining = total * fraction;
  for (let index = 0; index < segmentCount; index++) {
    const a = path[index];
    const b = path[index + 1];
    const length = distance(a, b);
    if (length > 0 && remaining <= length) {
      const ratio = remaining / length;
      return [a[0] + (b[0] - a[0]) * ratio, a[1] + (b[1] - a[1]) * ratio];
    }
    remaining -= length;
  }
  return path[path.length - 1];
}
