// writes src/rail-lines.gen.json, the track trains can take between stations.
// it keeps only the dashboard geometry some station-to-station route uses, so
// sidings and yards stay out of the app. run with: node scripts/build-rail-lines.mjs
import { readFileSync, writeFileSync } from "node:fs";

const read = (path) =>
  JSON.parse(readFileSync(new URL(path, import.meta.url), "utf8"));
const network = read("../../dashboard/src/assets/rail-network.geojson");
const stations = read("../../network_graphs/irish_rail_stations.json");

const SNAP_METRES = 600;
const TOLERANCE_METRES = 20;
const SCALE = 1e5;

const flat = ([longitude, latitude]) => [
  longitude * 111_320 * Math.cos((53.4 * Math.PI) / 180),
  latitude * 111_320,
];

const nodes = [];
const edges = [];
const byKey = new Map();

function node(point) {
  const key = point.map((value) => Math.round(value * SCALE)).join();
  let index = byKey.get(key);
  if (index === undefined) {
    index = nodes.length;
    byKey.set(key, index);
    nodes.push(flat(point));
    edges.push(new Map());
  }
  return index;
}

function link(a, b) {
  if (a === b) return;
  const length = Math.hypot(
    nodes[a][0] - nodes[b][0],
    nodes[a][1] - nodes[b][1],
  );
  edges[a].set(b, length);
  edges[b].set(a, length);
}

for (const { geometry } of network.features)
  for (const line of geometry.type === "LineString"
    ? [geometry.coordinates]
    : geometry.coordinates)
    line.reduce((from, to) => {
      const next = node(to);
      link(from, next);
      return next;
    }, node(line[0]));

function offset(point, a, b) {
  const [x, y] = [b[0] - a[0], b[1] - a[1]];
  const along = Math.max(
    0,
    Math.min(
      1,
      ((point[0] - a[0]) * x + (point[1] - a[1]) * y) / (x * x + y * y || 1),
    ),
  );
  return {
    along,
    distance: Math.hypot(
      point[0] - a[0] - along * x,
      point[1] - a[1] - along * y,
    ),
  };
}

const stops = [];
for (const station of stations) {
  const at = flat([station.longitude, station.latitude]);
  let best = { distance: SNAP_METRES };
  edges.forEach((links, a) => {
    for (const b of links.keys()) {
      if (b < a) continue;
      const found = offset(at, nodes[a], nodes[b]);
      if (found.distance < best.distance) best = { ...found, a, b };
    }
  });
  if (best.a !== undefined)
    stops.push({
      a: best.a,
      b: best.b,
      node: best.along < 0.5 ? best.a : best.b,
    });
}

const used = edges.map(() => new Set());
for (const { node: start } of stops) {
  const distance = new Map([[start, 0]]);
  const previous = new Map();
  const done = new Set();
  const queue = [[0, start]];
  while (queue.length) {
    const [length, current] = pop(queue);
    if (done.has(current)) continue;
    done.add(current);
    for (const [next, step] of edges[current]) {
      const total = length + step;
      if (total >= (distance.get(next) ?? Infinity)) continue;
      distance.set(next, total);
      previous.set(next, current);
      push(queue, [total, next]);
    }
  }
  for (const { node: end } of stops) {
    for (let current = end; previous.has(current);) {
      const from = previous.get(current);
      used[current].add(from);
      used[from].add(current);
      current = from;
    }
  }
}
for (const { a, b } of stops) {
  used[a].add(b);
  used[b].add(a);
}

function push(heap, entry) {
  let index = heap.push(entry) - 1;
  while (index) {
    const parent = (index - 1) >> 1;
    if (heap[parent][0] <= entry[0]) break;
    heap[index] = heap[parent];
    index = parent;
  }
  heap[index] = entry;
}

function pop(heap) {
  const first = heap[0];
  const last = heap.pop();
  if (!heap.length) return first;
  let index = 0;
  for (;;) {
    let child = index * 2 + 1;
    if (child >= heap.length) break;
    if (child + 1 < heap.length && heap[child + 1][0] < heap[child][0]) child++;
    if (heap[child][0] >= last[0]) break;
    heap[index] = heap[child];
    index = child;
  }
  heap[index] = last;
  return first;
}

function simplify(line) {
  if (line.length < 3) return line;
  const [first, last] = [line[0], line.at(-1)];
  let furthest = { distance: TOLERANCE_METRES };
  for (let index = 1; index < line.length - 1; index++) {
    // a loop starts and ends on the same node, so measure from that point
    const { distance } = offset(nodes[line[index]], nodes[first], nodes[last]);
    if (distance > furthest.distance) furthest = { distance, index };
  }
  if (furthest.index === undefined) return [first, last];
  return [
    ...simplify(line.slice(0, furthest.index + 1)),
    ...simplify(line.slice(furthest.index)).slice(1),
  ];
}

const positions = [...byKey.keys()].map((key) => key.split(",").map(Number));
const lines = [];
const drawn = new Set();
used.forEach((links, start) => {
  if (links.size === 2 || !links.size) return;
  for (let next of links) {
    if (drawn.has(`${start}:${next}`)) continue;
    const line = [start, next];
    while (used[next].size === 2 && next !== start) {
      const onward = [...used[next]].find((item) => item !== line.at(-2));
      line.push(onward);
      next = onward;
    }
    drawn.add(`${start}:${line[1]}`).add(`${line.at(-1)}:${line.at(-2)}`);
    lines.push(simplify(line).flatMap((index) => positions[index]));
  }
});

writeFileSync(
  new URL("../src/rail-lines.gen.json", import.meta.url),
  `[\n${lines.map((line) => JSON.stringify(line)).join(",\n")}\n]\n`,
);
console.log(
  `${lines.length} lines, ${lines.flat().length / 2} points, ${stops.length} stations`,
);
