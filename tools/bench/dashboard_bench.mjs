#!/usr/bin/env node
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { performance } from "node:perf_hooks";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(__dirname, "../..");

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith("?url")) {
      return { url: "data:text/javascript,export default '';", shortCircuit: true };
    }
    return nextResolve(specifier, context);
  },
});

const { busMotionPath, busMotionPosition } = await import(
  resolve(REPO_ROOT, "dashboard/src/utils/busMotion.ts")
);
const { decodePolyline } = await import(
  resolve(REPO_ROOT, "dashboard/src/utils/busShapes.ts")
);
const { railLinesFromCollection, trackPathBetween } = await import(
  resolve(REPO_ROOT, "dashboard/src/utils/railGeometry.ts")
);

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

function percentile(sorted, p) {
  if (sorted.length === 0) return 0;
  const idx = Math.min(sorted.length - 1, Math.max(0, Math.ceil((p / 100) * sorted.length) - 1));
  return sorted[idx];
}

function bench(iterations, fn) {
  fn();
  fn();
  const times = [];
  let sink = 0;
  const cpuStart = process.cpuUsage();
  for (let i = 0; i < iterations; i++) {
    const t0 = performance.now();
    sink += Number(fn()) || 0;
    times.push(performance.now() - t0);
  }
  const cpuDiff = process.cpuUsage(cpuStart);
  const cpuMsPerIter = (cpuDiff.user + cpuDiff.system) / 1000 / Math.max(1, iterations);
  times.sort((a, b) => a - b);
  const mean = times.reduce((a, b) => a + b, 0) / times.length;
  if (sink === Number.NEGATIVE_INFINITY) process.stderr.write("");
  return {
    min_ms: Number(times[0].toFixed(3)),
    p50_ms: Number(percentile(times, 50).toFixed(3)),
    p95_ms: Number(percentile(times, 95).toFixed(3)),
    max_ms: Number(times[times.length - 1].toFixed(3)),
    mean_ms: Number(mean.toFixed(3)),
    n: times.length,
    cpu_ms_per_iter: Number(cpuMsPerIter.toFixed(3)),
  };
}

const iterations = Math.max(5, Number(process.argv[2] || 20));

const busLine = [];
for (let i = 0; i < 200; i++) {
  const t = i / 199;
  busLine.push([-6.35 + t * 0.18, 53.30 + t * 0.09 + Math.sin(t * 14) * 0.002]);
}
const nowMs = Date.parse("2026-12-13T17:30:00Z");
const prevTs = "2026-12-13T17:29:00Z";
const currTs = "2026-12-13T17:29:45Z";
const vehiclePairs = [];
for (let i = 0; i < 500; i++) {
  const idx = 5 + (i % 170);
  const a = busLine[idx];
  const b = busLine[idx + 12];
  vehiclePairs.push([
    {
      vehicleId: `v${i}`,
      tripId: `t${i}`,
      shapeId: "shape-1",
      longitude: a[0],
      latitude: a[1],
      sourceTimestamp: prevTs,
      fetchedAt: prevTs,
    },
    {
      vehicleId: `v${i}`,
      tripId: `t${i}`,
      shapeId: "shape-1",
      longitude: b[0],
      latitude: b[1],
      sourceTimestamp: currTs,
      fetchedAt: currTs,
    },
  ]);
}

const samplePaths = vehiclePairs
  .map(([prev, curr]) => busMotionPath(prev, curr, busLine, nowMs))
  .filter(Boolean);

const encodedLines = [];
for (let i = 0; i < 200; i++) {
  const coords = [];
  for (let j = 0; j < 120; j++) {
    coords.push([-6.35 + j * 0.001 + i * 0.0001, 53.3 + j * 0.0006]);
  }
  encodedLines.push(encodePolyline(coords));
}

const geojson = JSON.parse(
  readFileSync(resolve(REPO_ROOT, "dashboard/src/assets/rail-network.geojson"), "utf8"),
);
const baseRailLines = railLinesFromCollection(geojson);
const railPairs = [
  [[-6.2499, 53.3514], [-6.1004, 53.2043]],
  [[-6.2929, 53.3464], [-6.9081, 53.1631]],
  [[-6.2499, 53.3514], [-6.0739, 53.3891]],
  [[-6.2499, 53.3514], [-6.1544, 53.4509]],
  [[-6.2389, 53.3396], [-6.1356, 53.2951]],
  [[-6.2591, 53.3434], [-6.2156, 53.3812]],
];

const results = {
  frontend_runtime_bus_motion_path: bench(iterations, () => {
    let total = 0;
    for (let i = 0; i < vehiclePairs.length; i++) {
      const p = busMotionPath(vehiclePairs[i][0], vehiclePairs[i][1], busLine, nowMs);
      if (p) total += p.length;
    }
    return total;
  }),
  frontend_runtime_bus_motion_pos: bench(iterations, () => {
    let acc = 0;
    for (let r = 0; r < 4; r++) {
      for (let i = 0; i < samplePaths.length; i++) {
        const pt = busMotionPosition(samplePaths[i], 0.35 + (i % 5) * 0.1);
        acc += pt[0] + pt[1];
      }
    }
    return acc;
  }),
  frontend_runtime_decode_polyline: bench(iterations, () => {
    let total = 0;
    for (let i = 0; i < encodedLines.length; i++) {
      total += decodePolyline(encodedLines[i]).length;
    }
    return total;
  }),
  frontend_runtime_rail_track_path: bench(Math.max(5, Math.floor(iterations / 2)), () => {
    const freshLines = baseRailLines.slice();
    let total = 0;
    for (const [from, to] of railPairs) {
      total += trackPathBetween(freshLines, from, to, true).length;
    }
    return total;
  }),
};

process.stdout.write(JSON.stringify(results) + "\n");
