"""Real daemon benchmark suite importing daemon.py and bus_daemon.py."""

from __future__ import annotations

import asyncio
import logging
import resource
import sys
import time
import tracemalloc
import types
from contextlib import asynccontextmanager
from typing import Any, Callable


def _import_real_rail_daemon():
    for mod_name in ("aiohttp", "psycopg", "psycopg_pool"):
        if mod_name not in sys.modules:
            try:
                __import__(mod_name)
            except ModuleNotFoundError:
                stub = types.ModuleType(mod_name)
                if mod_name == "aiohttp":
                    stub.ClientTimeout = lambda **kw: kw
                    stub.ClientSession = object
                    stub.ClientError = Exception
                elif mod_name == "psycopg_pool":
                    stub.AsyncConnectionPool = object
                sys.modules[mod_name] = stub
    import daemon

    logging.getLogger("daemon").setLevel(logging.ERROR)
    logging.getLogger("context_collector").setLevel(logging.ERROR)
    return daemon


class _NullAsyncConn:
    def __init__(self) -> None:
        self.executes = 0
        self.commits = 0

    async def execute(self, _sql: Any, _params: Any = None) -> "_NullAsyncConn":
        self.executes += 1
        return self

    async def executemany(self, _sql: Any, rows: Any) -> "_NullAsyncConn":
        self.executes += 1
        return self

    async def commit(self) -> None:
        self.commits += 1

    async def fetchone(self) -> None:
        return None

    async def fetchall(self) -> list[Any]:
        return []

    def __aiter__(self):
        async def _empty():
            if False:
                yield None

        return _empty()


class _NullAsyncPool:
    def __init__(self) -> None:
        self.conn = _NullAsyncConn()

    @asynccontextmanager
    async def connection(self):
        yield self.conn


def _build_current_trains_xml(n_trains: int = 80, tick: int = 0) -> str:
    rows = []
    for i in range(n_trains):
        rows.append(
            f"<objTrainPositions>"
            f"<TrainStatus>R</TrainStatus>"
            f"<TrainLatitude>{53.30 + (i + (tick % 3) * 0.01) * 0.002:.5f}</TrainLatitude>"
            f"<TrainLongitude>{-6.26 + i * 0.001:.5f}</TrainLongitude>"
            f"<TrainCode>E{100 + i}</TrainCode>"
            f"<TrainDate>13 Dec 2026</TrainDate>"
            f"<PublicMessage>E{100 + i}\\n17:20 - Bray to Howth (2 mins late)</PublicMessage>"
            f"<Direction>{'Northbound' if i % 2 == 0 else 'Southbound'}</Direction>"
            f"</objTrainPositions>"
        )
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<ArrayOfObjTrainPositions xmlns="http://api.irishrail.ie/realtime/">'
        + "".join(rows)
        + "</ArrayOfObjTrainPositions>"
    )


def _build_hacon_xml(n_trains: int = 80, tick: int = 0) -> str:
    rows = []
    for i in range(n_trains):
        rows.append(
            f"<objHaconPositions>"
            f"<TrainStatus>R</TrainStatus>"
            f"<TrainLatitude>{53.30 + i * 0.002:.5f}</TrainLatitude>"
            f"<TrainLongitude>{-6.26 + i * 0.001:.5f}</TrainLongitude>"
            f"<TrainCode>A{200 + i}</TrainCode>"
            f"<TrainDate>13 Dec 2026</TrainDate>"
            f"<Direction>{'Northbound' if i % 2 == 0 else 'Southbound'}</Direction>"
            f"<LastLocation>CNLLY</LastLocation>"
            f"<LastLocationType>D</LastLocationType>"
            f"<NextLocation>MLHID</NextLocation>"
            f"<Difference>{(i + tick) % 300}</Difference>"
            f"<TrainOrigin>BRAY</TrainOrigin>"
            f"<TrainDestination>HOWTH</TrainDestination>"
            f"<TrainOriginTime>13/12/2026 17:00:00</TrainOriginTime>"
            f"<TrainDestinationTime>13/12/2026 18:10:00</TrainDestinationTime>"
            f"<ScheduledDeparture>13/12/2026 17:20:00</ScheduledDeparture>"
            f"<ScheduledArrival>13/12/2026 17:25:00</ScheduledArrival>"
            f"</objHaconPositions>"
        )
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<ArrayOfObjHaconPositions xmlns="http://api.irishrail.ie/realtime/">'
        + "".join(rows)
        + "</ArrayOfObjHaconPositions>"
    )


def _build_station_board_xml(station_code: str, n_entries: int = 18, tick: int = 0) -> str:
    rows = []
    for i in range(n_entries):
        rows.append(
            f"<objStationData>"
            f"<Servertime>2026-12-13T17:25:00</Servertime>"
            f"<Traincode>E{300 + i}</Traincode>"
            f"<Stationfullname>Dublin Connolly</Stationfullname>"
            f"<Stationcode>{station_code}</Stationcode>"
            f"<Querytime>17:25:00</Querytime>"
            f"<Traindate>13 Dec 2026</Traindate>"
            f"<Origin>Bray</Origin>"
            f"<Destination>Howth</Destination>"
            f"<Origintime>16:45</Origintime>"
            f"<Destinationtime>18:05</Destinationtime>"
            f"<Status>En Route</Status>"
            f"<Lastlocation>Arrived Tara Street</Lastlocation>"
            f"<Duein>{(i + 1) * 3}</Duein>"
            f"<Late>{(i + tick) % 5}</Late>"
            f"<Scharrival>17:{(22 + i) % 60:02d}</Scharrival>"
            f"<Schdepart>17:{(23 + i) % 60:02d}</Schdepart>"
            f"<Exparrival>17:{(24 + i) % 60:02d}</Exparrival>"
            f"<Expdepart>17:{(25 + i) % 60:02d}</Expdepart>"
            f"<Direction>{'Northbound' if i % 2 == 0 else 'Southbound'}</Direction>"
            f"<Traintype>DART</Traintype>"
            f"<Locationtype>S</Locationtype>"
            f"</objStationData>"
        )
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<ArrayOfObjStationData xmlns="http://api.irishrail.ie/realtime/">'
        + "".join(rows)
        + "</ArrayOfObjStationData>"
    )


def _build_gtfs_trip_updates_payload(n_trips: int = 200, stops_per_trip: int = 10) -> dict[str, Any]:
    entities = []
    base_ts = 1765646700
    for t in range(n_trips):
        stop_updates = [
            {
                "stopSequence": s + 1,
                "stopId": f"8220DB{t % 50:03d}{s:02d}",
                "arrival": {"delay": (s * 15) % 180, "time": base_ts + s * 120},
                "departure": {"delay": (s * 15 + 5) % 180, "time": base_ts + s * 120 + 20},
                "scheduleRelationship": "SCHEDULED",
            }
            for s in range(stops_per_trip)
        ]
        entities.append(
            {
                "id": f"tu-{t}",
                "tripUpdate": {
                    "trip": {
                        "tripId": f"trip-{t}",
                        "routeId": f"route-{t % 40}",
                        "startTime": "17:00:00",
                        "startDate": "20261213",
                        "scheduleRelationship": "SCHEDULED",
                    },
                    "vehicle": {"id": f"veh-{t}"},
                    "timestamp": base_ts,
                    "stopTimeUpdate": stop_updates,
                },
            }
        )
    return {
        "header": {
            "gtfsRealtimeVersion": "2.0",
            "incrementality": "FULL_DATASET",
            "timestamp": base_ts,
        },
        "entity": entities,
    }


def _build_gtfs_vehicles_payload(n_vehicles: int = 1000) -> dict[str, Any]:
    base_ts = 1765646700
    entities = [
        {
            "id": f"vp-{i}",
            "vehicle": {
                "trip": {
                    "tripId": f"trip-{i % 200}",
                    "routeId": f"route-{i % 40}",
                    "startTime": "17:00:00",
                    "startDate": "20261213",
                    "scheduleRelationship": "SCHEDULED",
                },
                "vehicle": {"id": f"bus-{i}", "label": f"SG{i:03d}"},
                "position": {
                    "latitude": 53.30 + (i % 100) * 0.001,
                    "longitude": -6.30 + (i % 100) * 0.001,
                    "bearing": float(i % 360),
                    "speed": 9.5,
                },
                "currentStopSequence": (i % 25) + 1,
                "stopId": f"8220DB{i % 500:04d}",
                "currentStatus": "IN_TRANSIT_TO",
                "timestamp": base_ts + (i % 60),
            },
        }
        for i in range(n_vehicles)
    ]
    return {
        "header": {
            "gtfsRealtimeVersion": "2.0",
            "incrementality": "FULL_DATASET",
            "timestamp": base_ts,
        },
        "entity": entities,
    }


def _bench_cpu_mem(
    fn: Callable[[], Any],
    iterations: int,
    summarize_ms: Callable[[list[float]], dict[str, float]],
    extra_counter: Callable[[], int] | None = None,
) -> dict[str, float]:
    fn()
    tracemalloc.start()
    tracemalloc.reset_peak()
    times_ms: list[float] = []
    before_count = extra_counter() if extra_counter else 0
    cpu_t0 = time.process_time()
    for _ in range(iterations):
        t0 = time.perf_counter()
        fn()
        times_ms.append((time.perf_counter() - t0) * 1000.0)
    cpu_ms = (time.process_time() - cpu_t0) * 1000.0
    after_count = extra_counter() if extra_counter else 0
    _, peak_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    rss_kb = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)

    metrics = summarize_ms(times_ms)
    metrics["cpu_ms_per_iter"] = round(cpu_ms / max(1, iterations), 3)
    metrics["peak_alloc_kb"] = round(peak_bytes / 1024.0, 2)
    metrics["max_rss_kb"] = round(rss_kb, 1)
    if extra_counter is not None:
        metrics["db_queries_per_req"] = round((after_count - before_count) / max(1, iterations), 2)
    return metrics


def run_daemon_suite(
    iterations: int,
    summarize_ms: Callable[[list[float]], dict[str, float]],
) -> dict[str, dict[str, float]]:
    scenarios: dict[str, dict[str, float]] = {}

    daemon_mod = _import_real_rail_daemon()
    rail_daemon = daemon_mod.IrishRailDaemon("postgresql://bench")
    pool = _NullAsyncPool()
    rail_daemon.pool = pool
    rail_daemon._type_map = {f"E{100 + i}": "D" for i in range(80)}
    rail_daemon._type_map_updated = time.monotonic() + 3600

    async def _noop_record_fetch(*args: Any, **kwargs: Any) -> None:
        return None

    async def _noop_refresh_type_map() -> None:
        return None

    rail_daemon.record_fetch = _noop_record_fetch  # type: ignore[method-assign]
    rail_daemon._refresh_type_map = _noop_refresh_type_map  # type: ignore[method-assign]

    station_codes = [f"ST{i:03d}" for i in range(50)]
    rail_daemon.station_codes = station_codes
    tick_box = [0]

    def run_rail_fetch_trains() -> None:
        tick_box[0] += 1
        xml = _build_current_trains_xml(80, tick=tick_box[0])
        rail_daemon.prev_trains_hash = None

        async def _fake_fetch(_endpoint: str, _params: Any = None) -> str:
            return xml

        rail_daemon.fetch_api = _fake_fetch  # type: ignore[method-assign]
        asyncio.run(rail_daemon.fetch_trains())

    def run_rail_fetch_hacon() -> None:
        tick_box[0] += 1
        xml = _build_hacon_xml(80, tick=tick_box[0])
        rail_daemon.prev_hacon_hash = None
        rail_daemon.prev_hacon_train_hashes.clear()

        async def _fake_fetch(_endpoint: str, _params: Any = None) -> str:
            return xml

        rail_daemon.fetch_api = _fake_fetch  # type: ignore[method-assign]
        asyncio.run(rail_daemon.fetch_hacon())

    board_xmls_by_station = {
        code: _build_station_board_xml(code, 18, tick=idx)
        for idx, code in enumerate(station_codes)
    }

    def run_rail_station_boards_50() -> None:
        rail_daemon.prev_boards_hashes.clear()
        rail_daemon.prev_train_at_station_hashes.clear()

        async def _fake_fetch(_endpoint: str, params: Any = None) -> str:
            return board_xmls_by_station[params["StationCode"]]

        rail_daemon.fetch_api = _fake_fetch  # type: ignore[method-assign]
        asyncio.run(rail_daemon.fetch_all_station_boards())

    scenarios["daemon_rail_fetch_trains_80"] = _bench_cpu_mem(
        run_rail_fetch_trains, iterations, summarize_ms, extra_counter=lambda: pool.conn.executes
    )
    scenarios["daemon_rail_fetch_hacon_80"] = _bench_cpu_mem(
        run_rail_fetch_hacon, iterations, summarize_ms, extra_counter=lambda: pool.conn.executes
    )
    scenarios["daemon_rail_station_boards_50"] = _bench_cpu_mem(
        run_rail_station_boards_50,
        max(5, iterations // 2),
        summarize_ms,
        extra_counter=lambda: pool.conn.executes,
    )

    import bus_daemon

    logging.getLogger("bus_daemon").setLevel(logging.ERROR)
    active_ids = bus_daemon.ActiveBusIds(
        feed_version_id=1,
        route_ids=frozenset(f"route-{i}" for i in range(40)),
        trip_routes={f"trip-{i}": f"route-{i % 40}" for i in range(200)},
    )
    tu_payload = _build_gtfs_trip_updates_payload(200, 10)
    vp_payload = _build_gtfs_vehicles_payload(1000)

    def run_bus_trip_updates_2k() -> int:
        parsed = bus_daemon.parse_realtime_feed(tu_payload)
        filtered = bus_daemon.filter_bus_realtime_feed(parsed, active_ids)
        hist = bus_daemon.bus_poll_delay_histogram(filtered.stop_updates, filtered.trip_freshness)
        return len(filtered.stop_updates) + len(hist)

    def run_bus_vehicles_1k() -> int:
        parsed = bus_daemon.parse_realtime_feed(vp_payload)
        filtered = bus_daemon.filter_bus_realtime_feed(parsed, active_ids)
        return len(filtered.vehicle_positions)

    scenarios["daemon_bus_trip_updates_2k"] = _bench_cpu_mem(
        run_bus_trip_updates_2k, max(5, iterations // 2), summarize_ms
    )
    scenarios["daemon_bus_vehicles_1k"] = _bench_cpu_mem(
        run_bus_vehicles_1k, max(5, iterations // 2), summarize_ms
    )

    return scenarios
