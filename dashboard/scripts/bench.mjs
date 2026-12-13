import { registerHooks } from "node:module";
import { performance } from "node:perf_hooks";

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith("?url")) {
      return { url: "data:text/javascript,export default '';", shortCircuit: true };
    }
    return nextResolve(specifier, context);
  },
});

const { busMotionPath, busMotionPosition } = await import("../src/utils/busMotion.ts");
const { busFleetDrawKey, busVehicleKey } = await import("../src/utils/busVehicles.ts");
const { busSourceStatus, busUpdateAge, soonestFeedExpiry } =
  await import("../src/utils/busRealtime.ts");
const { decodePolyline } = await import("../src/utils/busShapes.ts");
const { summarizeBusHistory } = await import("../src/utils/busHistory.ts");
const { aggregateHistory } = await import("../src/utils/railHistory.ts");
const { trackPathBetween } = await import("../src/utils/railGeometry.ts");

function encodeNumber(value) {
  let encoded = value < 0 ? ~(value << 1) : value << 1;
  let out = "";
  while (encoded >= 0x20) {
    out += String.fromCharCode((0x20 | (encoded & 0x1f)) + 63);
    encoded >>= 5;
  }
  out += String.fromCharCode(encoded + 63);
  return out;
}

function encodePolyline(coords) {
  let lastLat = 0;
  let lastLng = 0;
  let out = "";
  for (const [lng, lat] of coords) {
    const latE5 = Math.round(lat * 1e5);
    const lngE5 = Math.round(lng * 1e5);
    out += encodeNumber(latE5 - lastLat) + encodeNumber(lngE5 - lastLng);
    lastLat = latE5;
    lastLng = lngE5;
  }
  return out;
}

function bench(name, iterations, fn) {
  fn();
  fn();
  const times = [];
  let sink = 0;
  for (let i = 0; i < iterations; i++) {
    const start = performance.now();
    sink += Number(fn()) || 0;
    times.push(performance.now() - start);
  }
  times.sort((a, b) => a - b);
  const median = times[Math.floor(times.length / 2)];
  const min = times[0];
  const p95 = times[Math.min(times.length - 1, Math.floor(times.length * 0.95))];
  console.log(
    `${name.padEnd(48)} median=${median.toFixed(2).padStart(7)}ms  min=${min.toFixed(2).padStart(7)}ms  p95=${p95.toFixed(2).padStart(7)}ms  (sink=${sink})`,
  );
  return { name, median, min, p95 };
}

const now = Date.parse("2026-06-15T12:00:00Z");

const routeLine = Array.from({ length: 200 }, (_, i) => [
  -6.35 + i * 0.0012,
  53.3 + Math.sin(i * 0.05) * 0.015 + i * 0.0004,
]);
const encodedShape = encodePolyline(routeLine.slice(0, 150));

const prevVehicles = [];
const currVehicles = [];
for (let i = 0; i < 1000; i++) {
  const idx = (i * 7) % 180;
  const from = routeLine[idx];
  const to = routeLine[idx + 5];
  const base = {
    entityId: `ent-${i}`,
    vehicleId: `veh-${i}`,
    vehicleLabel: `SG${100 + i}`,
    tripId: `trip-${i}`,
    shapeId: `shape-${i % 20}`,
    routeId: `route-${i % 50}`,
    routeShortName: `${(i % 50) + 1}`,
    routeLongName: `Route ${(i % 50) + 1}`,
    operatorName: "Dublin Bus",
    headsign: "City Centre",
    bearing: 90,
    speedMetersPerSecond: 11.2,
    currentStopSequence: idx,
    stopId: `stop-${idx}`,
    currentStatus: "IN_TRANSIT_TO",
    occupancyStatus: "MANY_SEATS_AVAILABLE",
  };
  prevVehicles.push({
    ...base,
    longitude: from[0],
    latitude: from[1],
    sourceTimestamp: "2026-06-15T11:59:15Z",
    fetchedAt: "2026-06-15T11:59:20Z",
  });
  currVehicles.push({
    ...base,
    longitude: to[0],
    latitude: to[1],
    sourceTimestamp: "2026-06-15T11:59:45Z",
    fetchedAt: "2026-06-15T11:59:50Z",
  });
}

const fleet2000 = [...prevVehicles, ...currVehicles];
const motionPaths = Array.from({ length: 1000 }, (_, i) => {
  const start = i % 150;
  return routeLine.slice(start, start + 40);
});

const busStatuses = Array.from({ length: 2000 }, (_, i) => ({
  lastSuccessAt: new Date(now - (i % 300) * 1000).toISOString(),
  vehiclesLastSuccessAt: new Date(now - (i % 200) * 1000).toISOString(),
  tripUpdatesLastSuccessAt: new Date(now - (i % 250) * 1000).toISOString(),
  isLive: i % 3 !== 0,
}));

const busHistoryPoints = Array.from({ length: 2160 }, (_, i) => ({
  bucket: new Date(now - i * 3600_000).toISOString(),
  avgDelaySeconds: 120 + (i % 180),
  maxDelaySeconds: 600 + (i % 900),
  p95DelaySeconds: 300 + (i % 400),
  onTimePct: 75 + (i % 20),
  earlyCount: i % 10,
  lateCount: 15 + (i % 30),
  sampleCount: 50 + (i % 200),
  lastUpdated: "2026-06-15T12:00:00Z",
}));

const railHistoryPoints = Array.from({ length: 4320 }, (_, i) => ({
  bucket: new Date(now - i * 3600_000).toISOString().slice(0, 19) + "Z",
  avgLateMinutes: 2.5 + (i % 10) * 0.4,
  p95LateMinutes: 8 + (i % 15),
  maxLateMinutes: 15 + (i % 45),
  onTimePct: 80 + (i % 18),
  eventCount: 100 + (i % 300),
}));

const railLines = Array.from({ length: 20 }, (_, lineIdx) =>
  Array.from({ length: 101 }, (_, ptIdx) => [
    -9.0 + ptIdx * 0.03,
    52.0 + lineIdx * 0.12 + Math.sin(ptIdx * 0.1) * 0.01,
  ]),
);
const railPairs = Array.from({ length: 50 }, (_, i) => {
  const line = railLines[i % railLines.length];
  const a = line[(i * 3) % 40];
  const b = line[50 + ((i * 5) % 45)];
  return [
    [a[0] + 0.0002, a[1] - 0.0002],
    [b[0] - 0.0002, b[1] + 0.0002],
  ];
});

console.log("=== Dashboard Runtime Benchmarks ===");

bench("busMotionPath (1,000 vehicles x 200-pt shape)", 10, () => {
  let count = 0;
  for (let i = 0; i < currVehicles.length; i++) {
    const p = busMotionPath(prevVehicles[i], currVehicles[i], routeLine, now);
    if (p) count += p.length;
  }
  return count;
});

bench("busMotionPosition (1,000 vehicles x 40-pt path)", 25, () => {
  let sum = 0;
  for (let i = 0; i < motionPaths.length; i++) {
    const pt = busMotionPosition(motionPaths[i], 0.47);
    sum += pt[0];
  }
  return sum;
});

bench("busFleetDrawKey (2,000 vehicles)", 25, () => {
  return busFleetDrawKey(fleet2000, "veh-42", "route-12", ["trip-1", "trip-2"]).length;
});

bench("busVehicleKey (2,000 vehicles)", 25, () => {
  let len = 0;
  for (const v of fleet2000) len += busVehicleKey(v).length;
  return len;
});

bench("busRealtime (2,000 status/age/expiry checks)", 25, () => {
  let live = 0;
  for (const s of busStatuses) {
    const src = busSourceStatus(s, "vehicles", now);
    if (src?.isLive) live++;
    soonestFeedExpiry(s);
    busUpdateAge(s.lastSuccessAt, now);
  }
  return live;
});

bench("decodePolyline (500 shapes x 150 pts)", 20, () => {
  let pts = 0;
  for (let i = 0; i < 500; i++) pts += decodePolyline(encodedShape).length;
  return pts;
});

bench("summarizeBusHistory (2,160 hourly buckets)", 25, () => {
  return summarizeBusHistory(busHistoryPoints).sampleCount;
});

bench("aggregateHistory weekly (4,320 hourly pts)", 15, () => {
  return aggregateHistory(railHistoryPoints, 0, "week", now).length;
});

bench("aggregateHistory hourly (4,320 hourly pts)", 10, () => {
  return aggregateHistory(railHistoryPoints, 0, "hour", now).length;
});

bench("railGeometry trackPathBetween (50 pairs)", 10, () => {
  const freshLines = railLines.map((line) => line.map((pt) => [pt[0], pt[1]]));
  let total = 0;
  for (const [from, to] of railPairs) {
    total += trackPathBetween(freshLines, from, to).length;
  }
  return total;
});
