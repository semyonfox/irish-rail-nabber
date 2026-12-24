"""Network observations in report order. No labels or end-of-day routes here."""

from bisect import bisect_right
from collections import defaultdict, deque
from operator import attrgetter
from statistics import median
from typing import NamedTuple

from disruption_days import local_clock

# Conservative corridor mask. Express pairs stay separate from local pairs.
CORRIDORS = [
    "GALWY ORNMR ATHRY ATMON WLAWN BSLOE ATLNE CLARA TMORE PTRTN",
    "ATHRY CRGHW ARHAN GORT ENNIS SXMBR LMRCK",
    "ATLNE RSCMN CSREA BYHNS CLMRS MNLAJ CLBAR WPORT",
    "MNLAJ FXFRD BALNA",
    "MYNTH KCOCK ENFLD MLGAR ETOWN LFORD DRMOD CKOSH BOYLE BMOTE COLNY SLIGO",
    "BRAY GSTNS KCOOL WLOW RDRUM ARKLW GOREY ECRTY WXFRD RLSTD RLEPT",
    "KDARE ATHY CRLOW MNEBG KKNNY THTWN WFORD",
    "MLLOW BTEER MLSRT RMORE KLRNY KILCK FFORE TRLEE",
    "LMRKJ TIPRY CAHIR CLMEL CKOSR WFORD",
    "LMRCK CCONL BHILL NNAGH CJRDN RCREA BBRHY",
    "GHANE CGTWL MDLTN",
]
SINGLE = {(a, b) for line in CORRIDORS for a in line.split() for b in line.split() if a != b}
JUNCTIONS = set("CNLLY HWTHJ DCDRA GHANE MLLOW KDARE PTRTN ATLNE ATHRY LMRKJ BRAY".split())
RULES = [(5, 2, 60), (3, 2, 60), (10, 2, 60), (5, 1, 60),
         (5, 3, 60), (5, 2, 30), (5, 2, 90)]


class Pass(NamedTuple):
    t: int
    train: str
    line: str
    edge: tuple
    delay: int
    at: int
    entered: int | None
    loss: float | None


def service(train, origin, dest):
    return f"{train[0]} {origin}>{dest}"


def observations(points, normal):
    today = defaultdict(list)
    reports = []
    for t, train, origin, dest, station, late, at, source, change, entered in points:
        line = service(train, origin, dest)
        hour = local_clock(t) // 3600
        today[line, hour].append(late)
        today["network", hour].append(late)
        edge = source, station
        if change is not None:
            today[edge].append(change)
        loss = change - normal[edge] if change is not None and edge in normal else None
        reports.append(Pass(t, train, line, edge, late, at, entered, loss))
    return sorted(reports, key=lambda p: p.t), today


def triggers(reports, minutes, count, window):
    recent = defaultdict(dict)
    for p in reports:
        if p.loss is None or p.loss < 60 * minutes:
            continue
        here = recent[p.edge]
        here[p.train] = p
        live = sorted((q for q in here.values() if q.t > p.t - 60 * window), key=lambda q: q.t)
        if len(live) >= count:
            yield p, live, live[-count].t + 60 * window


def events(trouble):
    # Connected components over trigger times. A later link can join two groups.
    active = {}
    groups = []
    for item in trouble:
        p = item[0]
        groups.append([item])
        idx = len(groups) - 1
        for station in p.edge:
            if station in active:
                last, other = active[station]
                if p.t - last < 3600 and other != idx:
                    groups[idx].extend(groups[other])
                    groups[other] = []
                    for key, (t, j) in active.items():
                        if j == other:
                            active[key] = (t, idx)
            active[station] = (p.t, idx)
    ordered = [sorted(g, key=lambda item: item[0].t) for g in groups if g]
    return sorted(ordered, key=lambda g: g[0][0].t)


def turnarounds(moves):
    # A unique, immediately preceding inbound at this terminal. No platform
    # numbers in the export, so even these are only possible workings.
    waiting, last, pairs = defaultdict(list), {}, {}
    for t, station, kind, train, at, late, other in sorted(moves):
        queue = waiting[station]
        queue[:] = [m for m in queue if at - m[2] <= 2700]
        if kind == "in":
            queue.append((t, train, at, late, other))
        elif queue:
            s, incoming, arrived, delay, origin = queue.pop(0)
            if (not queue and last.get(station) == incoming and 240 <= at - arrived <= 2700
                    and origin == other and origin != "?" and incoming[0] == train[0]
                    and train != incoming and s <= t):
                pairs[train] = (t, incoming, arrived, delay, at, late, station)
        last[station] = train
    return pairs


def spread(item, reports, moves, pairs):
    p, live, _ = item
    a, b = p.edge
    exclude = {q.train for q in live}
    hits = {}
    start = bisect_right(reports, p.t, key=attrgetter("t"))
    stop = bisect_right(reports, p.t + 3600, key=attrgetter("t"))
    for q in reports[start:stop]:
        if q.train in exclude or q.loss is None or q.at <= p.at:
            continue
        if q.edge == p.edge and q.entered > p.entered:
            hits.setdefault("following", (q.loss, q.t - p.t))
        if p.edge in SINGLE and q.edge == (b, a):
            hits.setdefault("opposing", (q.loss, q.t - p.t))
        if b in JUNCTIONS and q.edge[0] == b and q.edge[1] != a and q.line != p.line:
            hits.setdefault("junction", (q.loss, q.t - p.t))
    if any(m[1] == b and m[2] == "in" and m[3] == p.train for m in moves):
        for t, station, kind, train, at, late, _ in sorted(moves):
            if station == b and kind == "out" and p.t < t <= p.t + 3600 and at > p.at:
                hits.setdefault("terminal", (late, t - p.t))
                if train in pairs and pairs[train][1] == p.train:
                    hits["return"] = (late, t - p.t)
    return hits


class Feed:
    """Advance the other trains' reports only up to the current fetch."""

    def __init__(self, reports, trouble, normal):
        self.normal = normal
        self.reports = deque(reports)
        self.trouble = deque(trouble)
        self.until = {}
        self.recent = defaultdict(deque)
        self.lines = defaultdict(dict)
        self.trigger_id = {}

    def advance(self, now):
        while self.reports and self.reports[0].t <= now:
            p = self.reports.popleft()
            if p.loss is not None:
                self.recent[p.edge].append(p)
            for key in ("network", p.line):
                self.lines[key][p.train] = p
        while self.trouble and self.trouble[0][0].t <= now:
            p, _, end = self.trouble.popleft()
            self.until[p.edge] = end
            self.trigger_id[p.edge] = p

    def residual(self, line, train, now):
        key = line, local_clock(now) // 3600
        if key not in self.normal:
            return 0
        recent = self.lines[line]
        old = [k for k, p in recent.items() if p.t <= now - 1800]
        for k in old:
            del recent[k]
        other = [p.delay for k, p in recent.items() if k != train and p.at <= now]
        return median(other) - self.normal[key] if other else 0

    def path(self, train, now, departed, route):
        self.advance(now)
        trigger = None
        total = [0.0] * 3
        peak = 0
        features = {}
        for (_, a), (order, b) in zip(route, route[1:]):
            edge = (a, b)
            for candidate in (edge, (b, a)) if edge in SINGLE else (edge,):
                if self.until.get(candidate, 0) > now and trigger is None:
                    trigger = self.trigger_id[candidate]
            recent = self.recent[edge]
            while recent and recent[0].t <= now - 3600:
                recent.popleft()
            ahead = {}
            for q in reversed(recent):
                if q.train != train and q.at <= departed <= now and now - departed <= 300:
                    ahead.setdefault(q.train, max(-600, min(600, q.loss)))
                    if len(ahead) == 3:
                        break
            if ahead:
                last = list(ahead.values())
                peak = max(peak, sum(last) / len(last))
                for i in range(3):
                    total[i] += sum(last[:i+1]) / min(len(last), i+1)
            features[order] = (trigger, *total, peak)
        return features
