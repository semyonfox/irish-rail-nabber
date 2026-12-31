import lines from "./rail-lines.gen.json";

export type Position = [longitude: number, latitude: number];

const metresPerDegree = 111_320;
const maxSnap = 600;

export function metres(from: Position, to: Position) {
  const scale = Math.cos((((from[1] + to[1]) / 2) * Math.PI) / 180);
  return (
    Math.hypot((to[0] - from[0]) * scale, to[1] - from[1]) * metresPerDegree
  );
}

export function positionOf(place: {
  latitude: number | null;
  longitude: number | null;
}): Position | null {
  const { latitude, longitude } = place;
  // the feed sends 0, 0 for a train it can't place
  return latitude === null || longitude === null || (!latitude && !longitude)
    ? null
    : [longitude, latitude];
}

export const railLines = lines.map((line) => {
  const positions: Position[] = [];
  for (let index = 0; index < line.length; index += 2)
    positions.push([line[index] / 1e5, line[index + 1] / 1e5]);
  return positions;
});

type Network = {
  nodes: Position[];
  links: Map<number, number>[];
};

let built: Network | undefined;

function network() {
  if (built) return built;
  const nodes: Position[] = [];
  const links: Map<number, number>[] = [];
  const known = new Map<string, number>();
  for (const line of railLines) {
    let previous: number | undefined;
    for (const position of line) {
      const key = position.join();
      let node = known.get(key);
      if (node === undefined) {
        node = nodes.push(position) - 1;
        known.set(key, node);
        links.push(new Map());
      }
      if (previous !== undefined && previous !== node) {
        const length = metres(nodes[previous], nodes[node]);
        links[previous].set(node, length);
        links[node].set(previous, length);
      }
      previous = node;
    }
  }
  built = { nodes, links };
  return built;
}

type Snap = { from: number; to: number; along: number; position: Position };

function snap({ nodes, links }: Network, point: Position): Snap | null {
  const scale = Math.cos((point[1] * Math.PI) / 180);
  let closest = maxSnap;
  let found: Snap | null = null;
  links.forEach((neighbours, from) => {
    const a = nodes[from];
    for (const to of neighbours.keys()) {
      if (to < from) continue;
      const b = nodes[to];
      const x = (b[0] - a[0]) * scale;
      const y = b[1] - a[1];
      const along = Math.max(
        0,
        Math.min(
          1,
          ((point[0] - a[0]) * scale * x + (point[1] - a[1]) * y) /
            (x * x + y * y),
        ),
      );
      const position: Position = [
        a[0] + along * (b[0] - a[0]),
        a[1] + along * (b[1] - a[1]),
      ];
      const distance = metres(point, position);
      if (distance >= closest) continue;
      closest = distance;
      found = { from, to, along, position };
    }
  });
  return found;
}

function between(graph: Network, start: Snap, end: Snap): Position[] | null {
  const { nodes, links } = graph;
  if (start.from === end.from && start.to === end.to)
    return [start.position, end.position];
  const open = new Map([
    [start.from, metres(start.position, nodes[start.from])],
    [start.to, metres(start.position, nodes[start.to])],
  ]);
  const previous = new Map<number, number>();
  const done = new Set<number>();
  let best = Infinity;
  let last: number | undefined;
  while (open.size) {
    let current = -1;
    let length = Infinity;
    for (const [node, distance] of open)
      if (distance < length) {
        current = node;
        length = distance;
      }
    if (length >= best) break;
    open.delete(current);
    done.add(current);
    if (current === end.from || current === end.to) {
      const total = length + metres(nodes[current], end.position);
      if (total < best) {
        best = total;
        last = current;
      }
    }
    for (const [next, step] of links[current]) {
      if (done.has(next) || length + step >= (open.get(next) ?? Infinity))
        continue;
      open.set(next, length + step);
      previous.set(next, current);
    }
  }
  if (last === undefined) return null;
  const path = [end.position];
  for (
    let node: number | undefined = last;
    node !== undefined;
    node = previous.get(node)
  )
    path.push(nodes[node]);
  path.push(start.position);
  return path.reverse();
}

// the track between a train's stops, in one piece per run of stops it can
// follow. the source has no track north of the border, so a Belfast train
// gets a line as far as Dundalk rather than a guess across the gap
export function railRoute(stops: Position[]) {
  const graph = network();
  const pieces: Position[][] = [];
  let piece: Position[] | undefined;
  let previous: Snap | null = null;
  for (const stop of stops) {
    const here = snap(graph, stop);
    const path = previous && here && between(graph, previous, here);
    if (path) {
      if (piece) piece.push(...path.slice(1));
      else pieces.push((piece = path));
    } else piece = undefined;
    previous = here;
  }
  return pieces;
}
