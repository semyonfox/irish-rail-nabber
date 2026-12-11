import type { BusVehicle } from "./busVehicles";

type Coordinate = [number, number];

const DEG_TO_RAD = Math.PI / 180;
const METERS_PER_DEGREE = 111_195;

function distance(a: Coordinate, b: Coordinate) {
  const scale = Math.cos(((a[1] + b[1]) * Math.PI) / 360);
  const dx = (b[0] - a[0]) * scale;
  const dy = b[1] - a[1];
  return Math.sqrt(dx * dx + dy * dy) * METERS_PER_DEGREE;
}

function project(point: Coordinate, line: Coordinate[]) {
  const px = point[0];
  const py = point[1];
  const scale = Math.cos(py * DEG_TO_RAD);
  let bestDistSq = Infinity;
  let bestProgress = 0;
  let bestIndex = 0;
  let bestX = px;
  let bestY = py;
  let progress = 0;

  for (let index = 0; index < line.length - 1; index++) {
    const a = line[index];
    const b = line[index + 1];
    const dLon = b[0] - a[0];
    const dy = b[1] - a[1];
    const dx = dLon * scale;
    const lenSq = dx * dx + dy * dy;
    const segLen = Math.sqrt(lenSq) * METERS_PER_DEGREE;
    const rawFraction = lenSq > 0 ? ((px - a[0]) * scale * dx + (py - a[1]) * dy) / lenSq : 0;
    const fraction = rawFraction <= 0 ? 0 : rawFraction >= 1 ? 1 : rawFraction;
    const cx = a[0] + dLon * fraction;
    const cy = a[1] + dy * fraction;
    const ox = (px - cx) * scale;
    const oy = py - cy;
    const distSq = ox * ox + oy * oy;
    if (distSq < bestDistSq) {
      bestDistSq = distSq;
      bestProgress = progress + segLen * fraction;
      bestIndex = index;
      bestX = cx;
      bestY = cy;
    }
    progress += segLen;
  }

  return {
    distance: Math.sqrt(bestDistSq) * METERS_PER_DEGREE,
    progress: bestProgress,
    index: bestIndex,
    coordinate: [bestX, bestY] as Coordinate,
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
  const lastIndex = path.length - 1;
  if (fraction >= 1) return path[lastIndex];
  if (lastIndex === 1) {
    const a = path[0];
    const b = path[1];
    return [a[0] + (b[0] - a[0]) * fraction, a[1] + (b[1] - a[1]) * fraction];
  }
  const scale = Math.cos(path[0][1] * DEG_TO_RAD);
  let total = 0;
  for (let index = 0; index < lastIndex; index++) {
    const a = path[index];
    const b = path[index + 1];
    const dx = (b[0] - a[0]) * scale;
    const dy = b[1] - a[1];
    total += Math.sqrt(dx * dx + dy * dy);
  }
  let remaining = total * fraction;
  for (let index = 0; index < lastIndex; index++) {
    const a = path[index];
    const b = path[index + 1];
    const dx = (b[0] - a[0]) * scale;
    const dy = b[1] - a[1];
    const length = Math.sqrt(dx * dx + dy * dy);
    if (length > 0 && remaining <= length) {
      const ratio = remaining / length;
      return [a[0] + (b[0] - a[0]) * ratio, a[1] + (b[1] - a[1]) * ratio];
    }
    remaining -= length;
  }
  return path[lastIndex];
}
