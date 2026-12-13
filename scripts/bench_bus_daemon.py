from __future__ import annotations

import argparse
import asyncio
import cProfile
import io
import json
import pstats
import sys
import time
import tracemalloc
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bus_daemon
from scripts import compact_bus_archive


class _MockCursor:
    def __init__(self, rows: list[tuple[Any, ...]] | None = None) -> None:
        self._rows = list(rows or [])
        self._idx = 0
        self.rowcount = len(self._rows)
        self.executemany_calls = 0
        self.executemany_rows = 0

    async def __aenter__(self) -> _MockCursor:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def fetchone(self) -> tuple[Any, ...] | None:
        if self._idx >= len(self._rows):
            return None
        row = self._rows[self._idx]
        self._idx += 1
        return row

    async def fetchall(self) -> list[tuple[Any, ...]]:
        remaining = self._rows[self._idx :]
        self._idx = len(self._rows)
        return remaining

    async def fetchmany(self, size: int = 10_000) -> list[tuple[Any, ...]]:
        chunk = self._rows[self._idx : self._idx + size]
        self._idx += len(chunk)
        return chunk

    async def executemany(self, _sql: Any, params_seq: Any) -> None:
        self.executemany_calls += 1
        self.executemany_rows += len(params_seq)


class _MockTx:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *args: object) -> None:
        return None


class _MockConnection:
    def __init__(self, query_results: list[list[tuple[Any, ...]]] | None = None) -> None:
        self._query_results = list(query_results or [])
        self.execute_calls = 0
        self.cursor_instance = _MockCursor()

    async def __aenter__(self) -> _MockConnection:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    def transaction(self) -> _MockTx:
        return _MockTx()

    def cursor(self) -> _MockCursor:
        return self.cursor_instance

    async def execute(self, _sql: Any, _params: Any = None, **_kwargs: Any) -> _MockCursor:
        self.execute_calls += 1
        rows = self._query_results.pop(0) if self._query_results else []
        return _MockCursor(rows)

    async def commit(self) -> None:
        return None


class _MockPool:
    def __init__(self, query_results: list[list[tuple[Any, ...]]] | None = None) -> None:
        self.conn = _MockConnection(query_results)

    def connection(self) -> _MockConnection:
        return self.conn


class _SyncMockCursor:
    def __init__(self, rows: list[tuple[Any, ...]] | None = None) -> None:
        self._rows = list(rows or [])

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class _SyncMockConnection:
    def __init__(self) -> None:
        self.statements: list[str] = []

    def execute(self, query: Any, _params: Any = None) -> _SyncMockCursor:
        self.statements.append(str(query))
        return _SyncMockCursor([(100, 123456789)])


def build_trip_updates_payload(num_trips: int = 200, stops_per_trip: int = 10) -> tuple[bytes, bus_daemon.ActiveBusIds]:
    entities = []
    route_ids: set[str] = set()
    trip_routes: dict[str, str] = {}
    base_ts = 1765480000
    for t in range(num_trips):
        route_id = f"4462_{t % 50}"
        trip_id = f"4462_{t:06d}"
        route_ids.add(route_id)
        trip_routes[trip_id] = route_id
        stop_updates = []
        for s in range(1, stops_per_trip + 1):
            stop_updates.append(
                {
                    "stopSequence": s,
                    "stopId": f"8220DB{1000 + (t + s) % 500:05d}",
                    "arrival": {"delay": (s * 15) - 30, "time": str(base_ts + s * 120)},
                    "departure": {"delay": (s * 15) - 20, "time": str(base_ts + s * 120 + 20)},
                    "scheduleRelationship": "SCHEDULED",
                }
            )
        entities.append(
            {
                "id": f"TU_{t}",
                "tripUpdate": {
                    "trip": {
                        "tripId": trip_id,
                        "startTime": f"{(6 + t % 16):02d}:{(t % 60):02d}:00",
                        "startDate": "20261211",
                        "scheduleRelationship": "SCHEDULED",
                        "routeId": route_id,
                    },
                    "vehicle": {"id": f"VEH_{t:04d}"},
                    "timestamp": str(base_ts),
                    "stopTimeUpdate": stop_updates,
                },
            }
        )
    payload = json.dumps(
        {
            "header": {
                "gtfsRealtimeVersion": "2.0",
                "incrementality": "FULL_DATASET",
                "timestamp": str(base_ts),
            },
            "entity": entities,
        }
    ).encode("utf-8")
    bus_ids = bus_daemon.ActiveBusIds(
        feed_version_id=1,
        route_ids=frozenset(route_ids),
        trip_routes=trip_routes,
    )
    return payload, bus_ids


def build_vehicles_payload(num_vehicles: int = 1000) -> tuple[bytes, bus_daemon.ActiveBusIds]:
    entities = []
    route_ids: set[str] = set()
    trip_routes: dict[str, str] = {}
    base_ts = 1765480000
    for v in range(num_vehicles):
        route_id = f"4462_{v % 100}"
        trip_id = f"4462_V{v:06d}"
        route_ids.add(route_id)
        trip_routes[trip_id] = route_id
        entities.append(
            {
                "id": f"VP_{v}",
                "vehicle": {
                    "trip": {
                        "tripId": trip_id,
                        "startTime": f"{(6 + v % 16):02d}:{(v % 60):02d}:00",
                        "startDate": "20261211",
                        "scheduleRelationship": "SCHEDULED",
                        "routeId": route_id,
                    },
                    "position": {
                        "latitude": 53.3498 + (v % 100) * 0.001,
                        "longitude": -6.2603 - (v % 100) * 0.001,
                        "bearing": float(v % 360),
                        "speed": 8.5,
                    },
                    "currentStopSequence": (v % 30) + 1,
                    "stopId": f"8220DB{1000 + v % 500:05d}",
                    "currentStatus": "IN_TRANSIT_TO",
                    "timestamp": str(base_ts),
                    "congestionLevel": "RUNNING_SMOOTHLY",
                    "occupancyStatus": "MANY_SEATS_AVAILABLE",
                    "occupancyPercentage": 40,
                    "vehicle": {
                        "id": f"VEH_{v:05d}",
                        "label": f"SG{v:03d}",
                        "licensePlate": f"261-D-{v:05d}",
                    },
                },
            }
        )
    payload = json.dumps(
        {
            "header": {
                "gtfsRealtimeVersion": "2.0",
                "incrementality": "FULL_DATASET",
                "timestamp": str(base_ts),
            },
            "entity": entities,
        }
    ).encode("utf-8")
    bus_ids = bus_daemon.ActiveBusIds(
        feed_version_id=1,
        route_ids=frozenset(route_ids),
        trip_routes=trip_routes,
    )
    return payload, bus_ids


def build_static_gtfs_zip(stop_times_rows: int = 100_000, shape_rows: int = 20_000) -> io.BytesIO:
    buf = io.BytesIO()
    num_trips = max(1, stop_times_rows // 20)
    num_shapes = max(1, shape_rows // 200)
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr(
            "agency.txt",
            "agency_id,agency_name,agency_url,agency_timezone\n"
            "DB,Dublin Bus,https://www.dublinbus.ie,Europe/Dublin\n",
        )
        zf.writestr(
            "routes.txt",
            "route_id,agency_id,route_short_name,route_long_name,route_type,route_color,route_text_color\n"
            + "".join(f"R{i},DB,{i},Route {i},3,FFFFFF,000000\n" for i in range(50)),
        )
        zf.writestr(
            "stops.txt",
            "stop_id,stop_code,stop_name,stop_lat,stop_lon,parent_station\n"
            + "".join(f"S{i},{i},Stop {i},{53.3 + i * 0.0001:.6f},{-6.2 - i * 0.0001:.6f},\n" for i in range(500)),
        )
        zf.writestr(
            "trips.txt",
            "route_id,service_id,trip_id,trip_headsign,direction_id,shape_id\n"
            + "".join(f"R{i % 50},SVC1,T{i},Headsign {i % 10},{i % 2},SH{i % num_shapes}\n" for i in range(num_trips)),
        )
        st_lines = ["trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"]
        for i in range(stop_times_rows):
            t_idx = i // 20
            seq = (i % 20) + 1
            hh = 6 + (seq // 4)
            mm = (seq * 15) % 60
            st_lines.append(f"T{t_idx},{hh:02d}:{mm:02d}:00,{hh:02d}:{mm:02d}:30,S{i % 500},{seq}\n")
        zf.writestr("stop_times.txt", "".join(st_lines))
        sh_lines = ["shape_id,shape_pt_lat,shape_pt_lon,shape_pt_sequence,shape_dist_traveled\n"]
        for i in range(shape_rows):
            sh_idx = i // 200
            seq = i % 200
            sh_lines.append(f"SH{sh_idx},{53.3 + seq * 0.0001:.6f},{-6.2 - seq * 0.0001:.6f},{seq},{seq * 10.5:.1f}\n")
        zf.writestr("shapes.txt", "".join(sh_lines))
    buf.seek(0)
    return buf


def _measure(fn: Any, iterations: int = 3) -> tuple[float, float, int]:
    fn()
    times_ms: list[float] = []
    for _ in range(iterations):
        t0 = time.perf_counter()
        fn()
        times_ms.append((time.perf_counter() - t0) * 1000.0)
    tracemalloc.start()
    tracemalloc.reset_peak()
    fn()
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return min(times_ms), sum(times_ms) / len(times_ms), peak


def bench_trip_updates_parse_filter(iterations: int) -> dict[str, Any]:
    payload, bus_ids = build_trip_updates_payload(200, 10)

    def run() -> None:
        parsed = bus_daemon.parse_realtime_feed(payload)
        bus_daemon.filter_bus_realtime_feed(parsed, bus_ids)

    best_ms, avg_ms, peak = _measure(run, iterations)
    return {"best_ms": best_ms, "avg_ms": avg_ms, "peak_kb": peak / 1024.0}


def bench_trip_updates_db_write(iterations: int) -> dict[str, Any]:
    payload, bus_ids = build_trip_updates_payload(200, 10)
    feed = bus_daemon.filter_bus_realtime_feed(bus_daemon.parse_realtime_feed(payload), bus_ids)
    fetched_at = datetime(2026, 12, 11, 20, 0, tzinfo=timezone.utc)

    def run_changed() -> None:
        daemon = bus_daemon.NtaBusDaemon("postgresql://test")
        daemon.pool = _MockPool([[("bigint",)], [(fetched_at,)]])
        daemon._previous_update_feed = 1
        asyncio.run(daemon._insert_trip_updates(1, feed.stop_updates, feed.trip_freshness, fetched_at))

    def run_unchanged() -> None:
        daemon = bus_daemon.NtaBusDaemon("postgresql://test")
        daemon.pool = _MockPool([[(fetched_at,)]])
        daemon._previous_update_feed = 1
        daemon._previous_update_hashes = {
            (1, *u.state_key): u.update_hash for u in feed.stop_updates
        }
        asyncio.run(daemon._insert_trip_updates(1, feed.stop_updates, feed.trip_freshness, fetched_at))

    c_best, c_avg, c_peak = _measure(run_changed, iterations)
    u_best, u_avg, u_peak = _measure(run_unchanged, iterations)
    return {
        "changed_2000": {"best_ms": c_best, "avg_ms": c_avg, "peak_kb": c_peak / 1024.0},
        "unchanged_2000": {"best_ms": u_best, "avg_ms": u_avg, "peak_kb": u_peak / 1024.0},
    }


def bench_vehicles_parse_filter(iterations: int) -> dict[str, Any]:
    payload, bus_ids = build_vehicles_payload(1000)

    def run() -> None:
        parsed = bus_daemon.parse_realtime_feed(payload)
        bus_daemon.filter_bus_realtime_feed(parsed, bus_ids)

    best_ms, avg_ms, peak = _measure(run, iterations)
    return {"best_ms": best_ms, "avg_ms": avg_ms, "peak_kb": peak / 1024.0}


def bench_active_bus_ids_load(iterations: int) -> dict[str, Any]:
    routes = [(f"4462_{i}",) for i in range(382)]
    trips = [(f"4462_T{i:06d}", f"4462_{i % 382}") for i in range(200_000)]

    def run() -> None:
        daemon = bus_daemon.NtaBusDaemon("postgresql://test")
        daemon.pool = _MockPool([routes, trips])
        asyncio.run(daemon._load_active_bus_ids(1))

    best_ms, avg_ms, peak = _measure(run, iterations)
    return {"best_ms": best_ms, "avg_ms": avg_ms, "peak_kb": peak / 1024.0}


def bench_static_gtfs(iterations: int) -> dict[str, Any]:
    buf = build_static_gtfs_zip(100_000, 20_000)

    def run() -> None:
        buf.seek(0)
        sel = bus_daemon._select_static_feed_file(buf)
        buf.seek(0)
        with zipfile.ZipFile(buf) as zf:
            for _ in bus_daemon._iter_bus_stop_times(zf, sel.trip_ids):
                pass
            for _ in bus_daemon._iter_bus_shape_points(zf, sel.shape_ids):
                pass

    best_ms, avg_ms, peak = _measure(run, iterations)
    return {"best_ms": best_ms, "avg_ms": avg_ms, "peak_kb": peak / 1024.0}


def bench_archive_compaction_prep(iterations: int) -> dict[str, Any]:
    archive = compact_bus_archive.ARCHIVES["bus_stop_observations"]
    col_names = [
        "feed_version_id",
        "entity_id",
        "trip_id",
        "route_id",
        "service_date",
        "vehicle_id",
        "trip_instance_key",
        "stop_id",
        "stop_sequence",
        "schedule_relationship",
        "arrival_time",
        "departure_time",
        "arrival_delay_seconds",
        "departure_delay_seconds",
        "update_hash",
        "source_timestamp",
        "fetched_at",
        "last_seen_at",
        "trip_schedule_relationship",
    ]
    start = datetime(2026, 12, 11, 18, 0, tzinfo=timezone.utc)
    end = datetime(2026, 12, 11, 19, 0, tzinfo=timezone.utc)

    def run() -> None:
        conn = _SyncMockConnection()
        for _ in range(500):
            compact_bus_archive.copy_range(conn, archive, start, end, col_names)

    best_ms, avg_ms, peak = _measure(run, iterations)
    return {"best_ms": best_ms, "avg_ms": avg_ms, "peak_kb": peak / 1024.0}


def run_profile() -> None:
    payload, bus_ids = build_trip_updates_payload(200, 10)
    profiler = cProfile.Profile()
    profiler.enable()
    for _ in range(5):
        parsed = bus_daemon.parse_realtime_feed(payload)
        bus_daemon.filter_bus_realtime_feed(parsed, bus_ids)
    profiler.disable()
    stats = pstats.Stats(profiler).sort_stats("cumulative")
    stats.print_stats(25)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--iterations", type=int, default=3)
    parser.add_argument("--profile", action="store_true")
    args = parser.parse_args()

    if args.profile:
        run_profile()
        return

    results = {
        "trip_updates_2000_parse_filter": bench_trip_updates_parse_filter(args.iterations),
        "trip_updates_2000_db_write": bench_trip_updates_db_write(args.iterations),
        "vehicles_1000_parse_filter": bench_vehicles_parse_filter(args.iterations),
        "active_bus_ids_200k_load": bench_active_bus_ids_load(args.iterations),
        "static_gtfs_100k_stoptimes_20k_shapes": bench_static_gtfs(args.iterations),
        "archive_compaction_500_copy_ranges": bench_archive_compaction_prep(args.iterations),
    }
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
