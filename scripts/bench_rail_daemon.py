#!/usr/bin/env python3
"""Reproducible offline benchmark and profiler for the rail daemon and context collector."""

import argparse
import asyncio
import cProfile
import logging
import pstats
import statistics
import sys
import time
import tracemalloc
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from context_collector import WEATHER_STATIONS, ContextCollector
from daemon import IrishRailDaemon


class FakeCursor:
    def __init__(self, stats: dict[str, int]) -> None:
        self._stats = stats
        self.rowcount = 0

    async def __aenter__(self) -> "FakeCursor":
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False

    async def executemany(self, query: str, rows: list[Any]) -> None:
        self._stats["executemany"] += 1
        self._stats["rows"] += len(rows)
        self.rowcount = len(rows)

    async def execute(self, query: str, params: Any = None) -> "FakeCursor":
        self._stats["execute"] += 1
        self.rowcount = 1
        return self

    async def fetchone(self) -> Any:
        return None

    async def fetchall(self) -> list[Any]:
        return []

    def __aiter__(self):
        async def _empty():
            if False:
                yield None

        return _empty()


class FakeConnection:
    def __init__(self, stats: dict[str, int]) -> None:
        self._stats = stats

    def cursor(self) -> FakeCursor:
        return FakeCursor(self._stats)

    async def execute(self, query: str, params: Any = None) -> FakeCursor:
        self._stats["execute"] += 1
        return FakeCursor(self._stats)

    async def commit(self) -> None:
        self._stats["commit"] += 1

    async def rollback(self) -> None:
        self._stats["rollback"] += 1


class FakePool:
    def __init__(self) -> None:
        self.stats = {"execute": 0, "executemany": 0, "rows": 0, "commit": 0, "rollback": 0}
        self.closed = False

    @asynccontextmanager
    async def connection(self):
        yield FakeConnection(self.stats)


def build_trains_xml(count: int, poll_idx: int, moving: int = 2, prefix: str = "A") -> str:
    items = []
    for i in range(count):
        code = f"{prefix}{100 + i}"
        moved = 1 if i < moving else 0
        lat = 53.3498 + (i * 0.001) + (moved * poll_idx * 0.0007)
        lon = -6.2603 - (i * 0.001) - (moved * poll_idx * 0.0005)
        items.append(
            f"<objTrainPositions>"
            f"<TrainStatus>R</TrainStatus>"
            f"<TrainLatitude>{lat:.5f}</TrainLatitude>"
            f"<TrainLongitude>{lon:.5f}</TrainLongitude>"
            f"<TrainCode>{code}</TrainCode>"
            f"<TrainDate>11 Dec 2026</TrainDate>"
            f"<PublicMessage>{code}\\n10:00 - Dublin Connolly to Rosslare Europort (2 mins late)\\nDeparted Bray</PublicMessage>"
            f"<Direction>Southbound</Direction>"
            f"</objTrainPositions>"
        )
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<ArrayOfObjTrainPositions xmlns="http://api.irishrail.ie/realtime/">'
        + "".join(items)
        + "</ArrayOfObjTrainPositions>"
    )


def build_hacon_xml(count: int, poll_idx: int, moving: int = 2, prefix: str = "A") -> str:
    items = []
    for i in range(count):
        code = f"{prefix}{100 + i}"
        moved = 1 if i < moving else 0
        lat = 53.3498 + (i * 0.001) + (moved * poll_idx * 0.0007)
        lon = -6.2603 - (i * 0.001) - (moved * poll_idx * 0.0005)
        diff = 60 + (moved * poll_idx * 15)
        items.append(
            f"<objTrainPositionsHacon>"
            f"<TrainStatus>R</TrainStatus>"
            f"<TrainLatitude>{lat:.5f}</TrainLatitude>"
            f"<TrainLongitude>{lon:.5f}</TrainLongitude>"
            f"<TrainCode>{code}</TrainCode>"
            f"<TrainDate>11 Dec 2026</TrainDate>"
            f"<Direction>Southbound</Direction>"
            f"<LastLocationType>D</LastLocationType>"
            f"<LastLocation>BRAY</LastLocation>"
            f"<NextLocation>GRYST</NextLocation>"
            f"<Difference>{diff}</Difference>"
            f"<TrainOrigin>CNLLY</TrainOrigin>"
            f"<TrainDestination>RSLRE</TrainDestination>"
            f"<TrainOriginTime>11/12/2026 10:00:00</TrainOriginTime>"
            f"<TrainDestinationTime>11/12/2026 12:45:00</TrainDestinationTime>"
            f"<ScheduledDeparture>11/12/2026 10:42:00</ScheduledDeparture>"
            f"<ScheduledArrival>11/12/2026 10:41:00</ScheduledArrival>"
            f"</objTrainPositionsHacon>"
        )
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<ArrayOfObjTrainPositionsHacon xmlns="http://api.irishrail.ie/realtime/">'
        + "".join(items)
        + "</ArrayOfObjTrainPositionsHacon>"
    )


def build_station_board_xml(station_code: str, events: int, poll_idx: int, prefix: str = "E") -> str:
    items = []
    sec = (poll_idx * 7) % 60
    for i in range(events):
        late = (i + poll_idx) % 6 if i < 2 else (i % 4)
        exp_min = 10 + i + late
        items.append(
            f"<objStationData>"
            f"<Servertime>2026-12-11T10:15:{sec:02d}.123</Servertime>"
            f"<Traincode>{prefix}{200 + i}</Traincode>"
            f"<Stationfullname>Station {station_code}</Stationfullname>"
            f"<Stationcode>{station_code}</Stationcode>"
            f"<Querytime>10:15:{sec:02d}</Querytime>"
            f"<Traindate>11 Dec 2026</Traindate>"
            f"<Origin>Dublin Connolly</Origin>"
            f"<Destination>Bray</Destination>"
            f"<Origintime>09:45</Origintime>"
            f"<Destinationtime>10:55</Destinationtime>"
            f"<Status>En Route</Status>"
            f"<Lastlocation>Arrived Shankill</Lastlocation>"
            f"<Duein>{5 + i}</Duein>"
            f"<Late>{late}</Late>"
            f"<Exparrival>10:{exp_min:02d}</Exparrival>"
            f"<Expdepart>10:{exp_min + 1:02d}</Expdepart>"
            f"<Scharrival>10:{10 + i:02d}</Scharrival>"
            f"<Schdepart>10:{11 + i:02d}</Schdepart>"
            f"<Direction>Southbound</Direction>"
            f"<Traintype>DART</Traintype>"
            f"<Locationtype>S</Locationtype>"
            f"</objStationData>"
        )
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<ArrayOfObjStationData xmlns="http://api.irishrail.ie/realtime/">'
        + "".join(items)
        + "</ArrayOfObjStationData>"
    )


def build_movements_xml(train_code: str, stops: int, poll_idx: int) -> str:
    items = []
    for i in range(stops):
        arr_min = 10 + i * 3 + (poll_idx if i == stops - 1 else 0)
        items.append(
            f"<objTrainMovements>"
            f"<TrainCode>{train_code}</TrainCode>"
            f"<TrainDate>11 Dec 2026</TrainDate>"
            f"<LocationCode>ST{i:02d}</LocationCode>"
            f"<LocationFullName>Stop {i:02d}</LocationFullName>"
            f"<LocationOrder>{i + 1}</LocationOrder>"
            f"<LocationType>{'O' if i == 0 else ('D' if i == stops - 1 else 'S')}</LocationType>"
            f"<TrainOrigin>Dublin Connolly</TrainOrigin>"
            f"<TrainDestination>Bray</TrainDestination>"
            f"<ScheduledArrival>10:{(10 + i * 3) % 60:02d}:00</ScheduledArrival>"
            f"<ScheduledDeparture>10:{(11 + i * 3) % 60:02d}:00</ScheduledDeparture>"
            f"<ExpectedArrival>10:{arr_min % 60:02d}:00</ExpectedArrival>"
            f"<ExpectedDeparture>10:{(arr_min + 1) % 60:02d}:00</ExpectedDeparture>"
            f"<Arrival>{'' if i > 5 else f'10:{arr_min % 60:02d}:00'}</Arrival>"
            f"<Departure>{'' if i > 5 else f'10:{(arr_min + 1) % 60:02d}:00'}</Departure>"
            f"<AutoArrival>1</AutoArrival>"
            f"<AutoDepart>1</AutoDepart>"
            f"<StopType>{'C' if i % 2 == 0 else '-'}</StopType>"
            f"</objTrainMovements>"
        )
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<ArrayOfObjTrainMovements xmlns="http://api.irishrail.ie/realtime/">'
        + "".join(items)
        + "</ArrayOfObjTrainMovements>"
    )


def build_weather_payload(day: str, poll_idx: int) -> list[dict[str, Any]]:
    date_str = "11-12-2026" if day == "today" else "10-12-2026"
    rows = []
    for hour in range(24):
        temp = 8.0 + (hour % 6) * 0.5 + (0.2 if day == "today" and hour == 23 and poll_idx > 0 else 0.0)
        rows.append(
            {
                "date": date_str,
                "reportTime": f"{hour:02d}:00",
                "temperature": f" {temp:.1f} ",
                "rainfall": " 0.0 ",
                "windSpeed": " 12 ",
                "windGust": "-",
                "windDirection": " 210 ",
                "humidity": " 84 ",
                "pressure": " 1014 ",
                "weatherDescription": "Cloudy",
            }
        )
    return rows


def make_daemon() -> tuple[IrishRailDaemon, FakePool]:
    daemon = IrishRailDaemon("postgresql://bench")
    pool = FakePool()
    daemon.pool = pool
    daemon._type_map = {f"A{100 + i}": "DART" for i in range(100)}
    from datetime import datetime

    daemon._type_map_updated = datetime.now()
    return daemon, pool


async def bench_fetch_trains(polls: int = 10, trains: int = 75, moving: int = 2) -> tuple[float, dict[str, int]]:
    daemon, pool = make_daemon()
    payloads = [build_trains_xml(trains, p, moving=moving) for p in range(polls)]
    idx = 0

    async def fake_fetch_api(endpoint: str, params: dict | None = None) -> str:
        return payloads[idx]

    daemon.fetch_api = fake_fetch_api
    t0 = time.perf_counter()
    for p in range(polls):
        idx = p
        await daemon.fetch_trains()
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return elapsed_ms, dict(pool.stats)


async def bench_fetch_hacon(polls: int = 10, trains: int = 75, moving: int = 2) -> tuple[float, dict[str, int]]:
    daemon, pool = make_daemon()
    payloads = [build_hacon_xml(trains, p, moving=moving) for p in range(polls)]
    idx = 0

    async def fake_fetch_api(endpoint: str, params: dict | None = None) -> str:
        return payloads[idx]

    daemon.fetch_api = fake_fetch_api
    t0 = time.perf_counter()
    for p in range(polls):
        idx = p
        await daemon.fetch_hacon()
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return elapsed_ms, dict(pool.stats)


async def bench_station_boards(polls: int = 2, stations: int = 50, events: int = 10) -> tuple[float, dict[str, int]]:
    daemon, pool = make_daemon()
    daemon.station_codes = [f"ST{i:03d}" for i in range(stations)]
    payloads = [
        {code: build_station_board_xml(code, events, p) for code in daemon.station_codes}
        for p in range(polls)
    ]
    idx = 0

    async def fake_fetch_api(endpoint: str, params: dict | None = None) -> str:
        return payloads[idx][params["StationCode"]]

    daemon.fetch_api = fake_fetch_api
    t0 = time.perf_counter()
    for p in range(polls):
        idx = p
        await daemon.fetch_all_station_boards()
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return elapsed_ms, dict(pool.stats)


async def bench_train_movements(polls: int = 2, trains: int = 40, stops: int = 15) -> tuple[float, dict[str, int]]:
    daemon, pool = make_daemon()
    trains_xml = build_trains_xml(trains, 0, moving=0)
    movement_payloads = [
        {f"A{100 + i}": build_movements_xml(f"A{100 + i}", stops, p) for i in range(trains)}
        for p in range(polls)
    ]
    idx = 0

    async def fake_fetch_api(endpoint: str, params: dict | None = None) -> str:
        if endpoint == "getCurrentTrainsXML":
            return trains_xml
        return movement_payloads[idx][params["TrainId"]]

    daemon.fetch_api = fake_fetch_api
    t0 = time.perf_counter()
    for p in range(polls):
        idx = p
        await daemon.fetch_all_train_movements()
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return elapsed_ms, dict(pool.stats)


async def bench_live_weather(polls: int = 2) -> tuple[float, dict[str, int]]:
    pool = FakePool()

    async def record_fetch(*args: Any, **kwargs: Any) -> None:
        return None

    collector = ContextCollector(pool, record_fetch)
    collector._stations_ready = True
    payloads = [
        {day: build_weather_payload(day, p) for day in ("today", "yesterday")}
        for p in range(polls)
    ]
    idx = 0

    async def fake_get_json(url: str) -> object:
        day = "today" if url.endswith("/today") else "yesterday"
        return payloads[idx][day]

    collector._get_json = fake_get_json
    t0 = time.perf_counter()
    for p in range(polls):
        idx = p
        await collector.fetch_live_weather()
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return elapsed_ms, dict(pool.stats)


async def bench_memory(cycles: int = 100) -> tuple[float, float, dict[str, int]]:
    daemon, _ = make_daemon()
    daemon.station_codes = [f"ST{i:03d}" for i in range(25)]
    current_cycle = 0

    async def fake_fetch_api(endpoint: str, params: dict | None = None) -> str:
        prefix = f"C{current_cycle:03d}"
        if endpoint == "getCurrentTrainsXML":
            return build_trains_xml(40, current_cycle, moving=2, prefix=prefix)
        if endpoint == "getHaconTrainsXML":
            return build_hacon_xml(40, current_cycle, moving=2, prefix=prefix)
        if endpoint == "getStationDataByCodeXML":
            return build_station_board_xml(params["StationCode"], 8, current_cycle, prefix=prefix)
        if endpoint == "getTrainMovementsXML":
            return build_movements_xml(params["TrainId"], 10, current_cycle)
        return ""

    daemon.fetch_api = fake_fetch_api
    tracemalloc.start()
    for c in range(cycles):
        current_cycle = c
        await daemon.fetch_trains()
        await daemon.fetch_hacon()
        await daemon.fetch_all_station_boards()
        if c % 10 == 0:
            await daemon.fetch_all_train_movements()
        if c % 25 == 24:
            await daemon.cleanup_stale_hashes()
    current_bytes, peak_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    cache_sizes = {
        "train_hashes": len(getattr(daemon, "prev_train_hashes", {})),
        "hacon_hashes": len(getattr(daemon, "prev_hacon_train_hashes", {})),
        "board_hashes": len(getattr(daemon, "prev_boards_hashes", {})),
        "station_event_hashes": len(getattr(daemon, "prev_train_at_station_hashes", {})),
        "movement_hashes": len(getattr(daemon, "prev_movement_hashes", {})),
    }
    return current_bytes / 1024.0, peak_bytes / 1024.0, cache_sizes


async def run_all(profile_target: str | None, runs: int) -> None:
    benchmarks = [
        ("fetch_trains", bench_fetch_trains),
        ("fetch_hacon", bench_fetch_hacon),
        ("fetch_all_station_boards", bench_station_boards),
        ("fetch_all_train_movements", bench_train_movements),
        ("fetch_live_weather", bench_live_weather),
    ]
    for name, fn in benchmarks:
        if profile_target and profile_target not in ("all", name):
            continue
        if profile_target in ("all", name):
            profiler = cProfile.Profile()
            profiler.enable()
            elapsed_ms, stats = await fn()
            profiler.disable()
            print(
                f"{name:28s} {elapsed_ms:8.2f} ms  rows={stats['rows']}  "
                f"batches={stats['executemany']}  executes={stats['execute']}  commits={stats['commit']}"
            )
            pstats.Stats(profiler).sort_stats("cumtime").print_stats(20)
        else:
            await fn()
            samples = []
            stats = {}
            for _ in range(runs):
                elapsed_ms, stats = await fn()
                samples.append(elapsed_ms)
            med = statistics.median(samples)
            lo = min(samples)
            print(
                f"{name:28s} median={med:7.2f} ms  min={lo:7.2f} ms  "
                f"rows={stats['rows']}  batches={stats['executemany']}  "
                f"executes={stats['execute']}  commits={stats['commit']}"
            )

    if not profile_target or profile_target == "memory":
        retained_kb, peak_kb, sizes = await bench_memory()
        print(f"{'memory (100 cycles)':28s} retained={retained_kb:8.1f} KiB  peak={peak_kb:8.1f} KiB  caches={sizes}")


def main() -> None:
    logging.disable(logging.CRITICAL)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default=None, help="benchmark name or 'all'")
    parser.add_argument("--runs", type=int, default=5, help="number of timed runs per benchmark")
    args = parser.parse_args()
    asyncio.run(run_all(args.profile, max(1, args.runs)))


if __name__ == "__main__":
    main()
