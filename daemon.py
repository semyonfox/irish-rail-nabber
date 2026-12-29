#!/usr/bin/env python3
"""Collect Irish Rail train positions, station boards and journeys.

This file holds the polling, the dedup state and the schedule. The rules live in
rail/: parsing and rows, feed health, service notices and rollups. Weather and road
traffic come from context_collector.py and run on the same schedule.
"""

import asyncio
import logging
import os
import re
import signal
import time
import xml.etree.ElementTree as ET
from datetime import datetime, time as day_time
from functools import partial
from typing import Dict, List, Optional

import aiohttp
from psycopg_pool import AsyncConnectionPool

from context_collector import ContextCollector
from rail.alert_impacts import compute_alert_impacts
from rail.arrival_ranges import refresh_arrival_ranges
from rail.calls import rollup_rail_calls
from rail.feed_health import (
    FEED_HEALTH_INTERVAL,
    FEED_STALE_SECONDS,
    FeedEvent,
    FeedHealth,
    next_feed_health,
    parse_feed_thresholds,
    stale_feeds,
)
from rail.filed_times import drop_impossible_times
from rail.notices import RAIL_NOTICES_ENABLED, RailNotices
from rail.parsing import (
    children_text,
    elapsed_ms,
    extract_text,
    parse_xml,
    stable_hash,
    to_irish_coordinate_pair,
)
from rail.rollups import refresh_delay_history_rollups, rollup_rail_segments
from rail.rows import (
    HACON_INSERT_SQL,
    MOVEMENT_INSERT_SQL,
    STATION_EVENT_INSERT_SQL,
    STATION_UPSERT_SQL,
    TRAIN_INSERT_SQL,
    hacon_fingerprint,
    hacon_row,
    movement_row,
    station_event_row,
    station_row,
)
from rail.stations import load_canonical_station_coords
from rail.timetable import DUBLIN, RailTimetable
from rail.trip_alerts import check_trip_alerts, expire_trip_alerts

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

BASE_URL = "http://api.irishrail.ie/realtime/realtime.asmx"

TYPE_MAP_REFRESH_INTERVAL = 300
TYPE_MAP_RETRY_SECONDS = 30
TRAIN_TYPE_LABELS = {"D": "DART", "M": "Mainline", "S": "Suburban"}

# the 171 boards go through this many at a time, not all at once
STATION_FETCH_CONCURRENCY = 30

UPSTREAM_REFRESH_SECONDS = 10
POLL_AFTER_REFRESH_SECONDS = 2

HASH_CLEANUP_INTERVAL = 3600
# evening arrivals can be filed the next morning. trains with no time at any stop
# are only asked for the first half, since some lines never report one
MOVEMENT_FOLLOWUP_SECONDS = 24 * 60 * 60
MOVEMENT_FOLLOWUP_UNTIMED_SECONDS = 12 * 60 * 60
MOVEMENT_FOLLOWUP_INTERVAL = 30 * 60

# fetch_history only backs the latest-status checks and the 14-day analysis
# report. it grew by about 50k rows a day with no limit
FETCH_HISTORY_RETENTION_DAYS = 30
FETCH_HISTORY_DELETE_BATCH = 50_000

# boards carry the time of the request, which would make every poll look changed
_TIMESTAMP_RE = re.compile(
    r"<(?:Servertime|Querytime)>[^<]*</(?:Servertime|Querytime)>"
)


class IrishRailDaemon:
    def __init__(self, db_url: str):
        self.db_url = db_url
        self.pool: Optional[AsyncConnectionPool] = None
        self.session: Optional[aiohttp.ClientSession] = None
        self.station_codes: List[str] = []

        self.prev_trains_hash: Optional[str] = None
        self.prev_boards_hashes: Dict[str, str] = {}
        self.prev_movement_hashes: Dict[tuple[str, str, str, int], str] = {}
        # None means live, otherwise the time it left the list
        self.movement_trains: Dict[tuple[str, str], Optional[float]] = {}
        self.movement_timed: set[tuple[str, str]] = set()
        self._movement_finals_captured = 0
        self._movement_pass_at = time.monotonic()
        self.prev_train_at_station_hashes: Dict[str, str] = {}

        self.prev_hacon_hash: Optional[str] = None
        self.prev_hacon_train_hashes: Dict[str, str] = {}

        self._type_map: Dict[str, str] = {}
        self._type_map_attempted_at: Optional[float] = None
        self._type_map_complete = False

        self.canonical_station_coords = load_canonical_station_coords()

        self._shutdown = asyncio.Event()

        self._started_at = time.monotonic()
        self._feed_health: Dict[str, FeedHealth] = {}
        self.feed_thresholds = parse_feed_thresholds(
            os.getenv("FEED_STALE_SECONDS", ""), FEED_STALE_SECONDS
        )
        # optional, gets a plain text POST (an ntfy topic URL works as is)
        self.feed_alert_url = os.getenv("FEED_ALERT_WEBHOOK_URL") or None

        # off with RAIL_NOTICES=0
        self.notices: Optional[RailNotices] = None

        # weather and road traffic, off with CONTEXT_COLLECTION=0
        self.context: Optional[ContextCollector] = None

    async def init(self):
        self.pool = AsyncConnectionPool(
            self.db_url, min_size=2, max_size=20, timeout=30
        )
        await self.pool.open()
        try:
            await self.seed_movement_followups()
        except Exception as e:
            logger.error(f"movement follow-ups not restored, collecting anyway: {e}")
        self.session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=20, connect=10)
        )
        if RAIL_NOTICES_ENABLED:
            self.notices = RailNotices(self.pool, self.session, self.record_fetch)
        if os.getenv("CONTEXT_COLLECTION", "1") != "0":
            self.context = ContextCollector(self.pool, self.record_fetch)
            await self.context.open()
        logger.info("daemon initialized (pool: 2-20, timeout: 20s)")

    async def close(self):
        if self.context:
            await self.context.close()
        if self.session:
            await self.session.close()
        if self.pool:
            await self.pool.close()
        logger.info("daemon shutdown complete")

    def _install_signal_handlers(self, loop):
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, self._handle_signal, sig)

    def _handle_signal(self, sig):
        logger.info(f"received {sig.name}, shutting down gracefully...")
        self._shutdown.set()

    async def fetch_api(self, endpoint: str, params: Dict = None) -> Optional[str]:
        """the response body, or None after three attempts"""
        url = f"{BASE_URL}/{endpoint}"

        for attempt in range(3):
            try:
                async with self.session.get(url, params=params) as resp:
                    if resp.status == 200:
                        return await resp.text()
                    logger.warning(
                        f"API {endpoint}: status {resp.status} (attempt {attempt + 1}/3)"
                    )
            except asyncio.TimeoutError:
                logger.warning(f"timeout {endpoint} (attempt {attempt + 1}/3)")
            except Exception as e:
                logger.warning(f"error {endpoint}: {e} (attempt {attempt + 1}/3)")

            if attempt < 2:
                await asyncio.sleep(2**attempt)

        logger.error(f"failed to fetch {endpoint} after 3 attempts")
        return None

    async def record_fetch(
        self,
        endpoint: str,
        count: int,
        status: str,
        error: str = None,
        duration_ms: int = 0,
    ):
        """feed health reads these rows, so every poll writes one even with no changes"""
        try:
            async with self.pool.connection() as conn:
                await conn.execute(
                    """INSERT INTO fetch_history
                       (endpoint, record_count, status, error_msg, duration_ms, fetched_at)
                       VALUES (%s, %s, %s, %s, %s, NOW())""",
                    (endpoint, count, status, error, duration_ms),
                )
                await conn.commit()
        except Exception as e:
            logger.warning(f"failed to record fetch: {e}")

    async def _refresh_type_map(self, force: bool = False):
        """rebuild train_code -> type map from type-filtered endpoints.
        a type whose fetch fails keeps its previous codes and the refresh is
        retried after TYPE_MAP_RETRY_SECONDS instead of the full interval"""
        now = time.monotonic()
        if self._type_map_attempted_at is not None:
            since = now - self._type_map_attempted_at
            if since < TYPE_MAP_RETRY_SECONDS:
                return
            if not force and self._type_map_complete and since < TYPE_MAP_REFRESH_INTERVAL:
                return
        self._type_map_attempted_at = now

        try:
            results = await asyncio.gather(
                *(self._fetch_train_codes_by_type(t) for t in TRAIN_TYPE_LABELS)
            )
        except Exception as e:
            self._type_map_complete = False
            logger.warning(f"type map refresh failed: {e}")
            return

        new_map = dict(self._type_map)
        failed = []
        for (train_type, label), codes in zip(TRAIN_TYPE_LABELS.items(), results):
            if codes is None:
                failed.append(train_type)
                continue
            new_map = {c: t for c, t in new_map.items() if t != label}
            new_map.update(dict.fromkeys(codes, label))

        self._type_map = new_map
        self._type_map_complete = not failed
        if failed:
            logger.warning(f"type map kept old codes for failed types {failed}")
        else:
            logger.info(f"type map refreshed: {len(new_map)} trains")

    async def _fetch_train_codes_by_type(self, train_type: str) -> Optional[set]:
        """train codes for one type (D/M/S), or None when the fetch failed"""
        xml = await self.fetch_api(
            "getCurrentTrainsXML_WithTrainType", {"TrainType": train_type}
        )
        if not xml:
            return None

        try:
            root = parse_xml(xml)
            return {
                extract_text(t, "TrainCode")
                for t in root
                if extract_text(t, "TrainCode")
            }
        except Exception as e:
            logger.debug(f"error fetching {train_type} trains: {e}")
            return None

    async def fetch_stations(self):
        start = datetime.now()
        xml = await self.fetch_api("getAllStationsXML")

        if not xml:
            await self.record_fetch("getAllStationsXML", 0, "failed", "no response")
            return

        try:
            root = parse_xml(xml)
            count = 0

            async with self.pool.connection() as conn:
                for station in root:
                    try:
                        values = station_row(station, self.canonical_station_coords)
                        if values is None:
                            continue
                        await conn.execute(STATION_UPSERT_SQL, values)
                        count += 1
                    except Exception as e:
                        logger.debug(f"station parse error: {e}")

                await conn.commit()

            logger.info("fetching station type classifications...")
            try:
                codes_by_type = await asyncio.gather(
                    *(self._fetch_stations_of_type(t) for t in TRAIN_TYPE_LABELS)
                )
                async with self.pool.connection() as conn:
                    # a station can be listed under several types, the last one wins
                    for station_type, codes in zip(TRAIN_TYPE_LABELS, codes_by_type):
                        for code in codes:
                            await conn.execute(
                                """UPDATE stations SET station_type = %s, is_dart = %s,
                                   updated_at = NOW() WHERE station_code = %s""",
                                (station_type, station_type == "D", code),
                            )
                    await conn.commit()
            except Exception as e:
                logger.warning(f"could not fetch station types: {e}")

            await self._load_station_codes()

            duration = elapsed_ms(start)
            await self.record_fetch(
                "getAllStationsXML", count, "success", duration_ms=duration
            )
            logger.info(
                f"stations: {count} records, {len(self.station_codes)} codes loaded"
            )

        except Exception as e:
            logger.error(f"stations fetch failed: {e}")
            await self.record_fetch("getAllStationsXML", 0, "failed", str(e))

    async def _load_station_codes(self) -> None:
        async with self.pool.connection() as conn:
            rows = await conn.execute(
                "SELECT station_code FROM stations ORDER BY station_code"
            )
            self.station_codes = [row[0] async for row in rows]

    async def _fetch_stations_of_type(self, station_type: str) -> set:
        """station codes for one type (D/M/S), empty when the fetch failed"""
        xml = await self.fetch_api(
            "getAllStationsXML_WithStationType", {"StationType": station_type}
        )
        if not xml:
            return set()

        try:
            root = parse_xml(xml)
            return {
                extract_text(s, "StationCode")
                for s in root
                if extract_text(s, "StationCode")
            }
        except Exception as e:
            logger.debug(f"error fetching {station_type} stations: {e}")
            return set()

    async def fetch_trains(self):
        """store every train when any train has moved, appeared or gone"""
        start = datetime.now()
        xml = await self.fetch_api("getCurrentTrainsXML")

        if not xml:
            await self.record_fetch("getCurrentTrainsXML", 0, "failed", "no response")
            return

        try:
            root = parse_xml(xml)

            trains_data = []
            parsed_trains = []
            for train in root:
                fields = children_text(train)
                code = fields.get("TrainCode", "")
                if not code:
                    continue
                lat_str = fields.get("TrainLatitude") or "0"
                lon_str = fields.get("TrainLongitude") or "0"
                trains_data.append(f"{code}:{lat_str}:{lon_str}")
                parsed_trains.append((code, lat_str, lon_str, fields))

            content_hash = stable_hash(*sorted(trains_data))

            if content_hash == self.prev_trains_hash:
                duration = elapsed_ms(start)
                # the API reads this count to tell trains standing still from
                # a feed with no trains, neither of which stores a snapshot
                await self.record_fetch(
                    "getCurrentTrainsXML",
                    len(parsed_trains),
                    "success",
                    duration_ms=duration,
                )
                return

            await self._refresh_type_map(
                force=any(code not in self._type_map for code, *_ in parsed_trains)
            )

            count = 0
            async with self.pool.connection() as conn:
                for code, lat_str, lon_str, fields in parsed_trains:
                    try:
                        lat, lon = to_irish_coordinate_pair(lat_str, lon_str)

                        values = (
                            code,
                            fields.get("TrainStatus", ""),
                            lat,
                            lon,
                            fields.get("TrainDate", ""),
                            fields.get("Direction", ""),
                            fields.get("PublicMessage", ""),
                            self._type_map.get(code),
                        )
                    except Exception as e:
                        logger.debug(f"train parse error: {e}")
                        continue

                    await conn.execute(TRAIN_INSERT_SQL, values)
                    count += 1

                await conn.commit()

            self.prev_trains_hash = content_hash
            duration = elapsed_ms(start)
            await self.record_fetch(
                "getCurrentTrainsXML", count, "success", duration_ms=duration
            )
            logger.info(f"trains: {count} records")

        except Exception as e:
            logger.error(f"trains fetch failed: {e}")
            await self.record_fetch("getCurrentTrainsXML", 0, "failed", str(e))

    async def fetch_hacon(self):
        """store the trains whose HACON fields changed.

        same trains as getCurrentTrainsXML, with fields it lacks: next location,
        delay in seconds, station codes and full datetimes. in the April 2026
        benchmark about 1 train in 75 changed per poll, so each has its own hash
        """
        start = datetime.now()
        xml = await self.fetch_api("getHaconTrainsXML")

        if not xml:
            await self.record_fetch("getHaconTrainsXML", 0, "failed", "no response")
            return

        try:
            # most polls repeat the last response, so skip parsing those
            content_hash = stable_hash(xml)
            if content_hash == self.prev_hacon_hash:
                duration = elapsed_ms(start)
                await self.record_fetch(
                    "getHaconTrainsXML", 0, "success", duration_ms=duration
                )
                return

            root = parse_xml(xml)

            pending_hashes: Dict[str, str] = {}
            inserted = 0
            unchanged = 0
            async with self.pool.connection() as conn:
                for train in root:
                    fields = children_text(train)
                    code = fields.get("TrainCode", "")
                    if not code:
                        continue

                    try:
                        fp = hacon_fingerprint(fields)
                        previous = pending_hashes.get(
                            code, self.prev_hacon_train_hashes.get(code)
                        )
                        if previous == fp:
                            unchanged += 1
                            continue

                        values = hacon_row(fields)
                    except Exception as e:
                        logger.debug(f"hacon parse error for {code}: {e}")
                        continue

                    await conn.execute(HACON_INSERT_SQL, values)
                    pending_hashes[code] = fp
                    inserted += 1

                await conn.commit()

            self.prev_hacon_train_hashes.update(pending_hashes)
            self.prev_hacon_hash = content_hash
            duration = elapsed_ms(start)
            await self.record_fetch(
                "getHaconTrainsXML", inserted, "success", duration_ms=duration
            )
            if inserted > 0:
                total = inserted + unchanged
                logger.info(
                    f"hacon: {inserted} inserted, {unchanged} unchanged "
                    f"({100 * unchanged / total:.0f}% per-train deduped)"
                )

        except Exception as e:
            logger.error(f"hacon fetch failed: {e}")
            await self.record_fetch("getHaconTrainsXML", 0, "failed", str(e))

    async def fetch_all_station_boards(self):
        """fetch every board at once, then store the changed ones one by one"""
        start = datetime.now()

        if not self.station_codes:
            await self._load_station_codes()

        if not self.station_codes:
            logger.warning("no stations loaded")
            return

        semaphore = asyncio.Semaphore(STATION_FETCH_CONCURRENCY)

        async def fetch_with_limit(code):
            async with semaphore:
                return await self._fetch_board_xml(code)

        fetch_tasks = [fetch_with_limit(code) for code in self.station_codes]
        board_results = await asyncio.gather(*fetch_tasks, return_exceptions=True)

        changed_count = 0
        had_success = False
        total_records = 0
        write_error = None

        for result in board_results:
            if isinstance(result, Exception):
                logger.debug(f"fetch error: {result}")
                continue

            station_code, xml = result
            if not xml:
                continue

            content_hash = stable_hash(_TIMESTAMP_RE.sub("", xml))
            if self.prev_boards_hashes.get(station_code) == content_hash:
                had_success = True
                continue

            try:
                count = await self._insert_station_events(station_code, xml)
            except ET.ParseError as e:
                logger.debug(f"board parse error for {station_code}: {e}")
                continue
            except Exception as e:
                logger.warning(f"board insert failed for {station_code}: {e}")
                write_error = write_error or f"{station_code}: {e}"
                continue

            self.prev_boards_hashes[station_code] = content_hash
            had_success = True
            changed_count += 1
            total_records += count

        duration = elapsed_ms(start)
        status = "success" if had_success and write_error is None else "failed"
        await self.record_fetch(
            "getStationDataByCodeXML",
            total_records,
            status,
            error=write_error,
            duration_ms=duration,
        )
        if changed_count > 0:
            logger.info(
                f"station boards: {total_records} records from "
                f"{changed_count}/{len(self.station_codes)} changed stations"
            )

    async def _fetch_board_xml(self, station_code: str) -> tuple:
        xml = await self.fetch_api(
            "getStationDataByCodeXML", {"StationCode": station_code}
        )
        return (station_code, xml)

    async def _insert_station_events(self, station_code: str, xml: str) -> int:
        """store the trains whose board entry changed and return how many.
        XML and storage errors reach the caller, which keeps the old board hash"""
        if not xml:
            return 0

        root = parse_xml(xml)
        pending_hashes: Dict[str, str] = {}
        count = 0

        async with self.pool.connection() as conn:
            for board in root:
                try:
                    fields = children_text(board)
                    if not fields.get("Traincode"):
                        continue
                    cache_key, fingerprint, values = station_event_row(fields, station_code)
                    previous = pending_hashes.get(
                        cache_key, self.prev_train_at_station_hashes.get(cache_key)
                    )
                    if previous == fingerprint:
                        continue

                except Exception as e:
                    logger.debug(f"board parse error for {station_code}: {e}")
                    continue

                await conn.execute(STATION_EVENT_INSERT_SQL, values)
                pending_hashes[cache_key] = fingerprint
                count += 1

            await conn.commit()

        self.prev_train_at_station_hashes.update(pending_hashes)
        return count

    async def seed_movement_followups(self):
        """restore unfinished recent journeys and their stop hashes after a restart"""
        async with self.pool.connection() as conn:
            cursor = await conn.execute(
                """WITH latest AS (
                       SELECT DISTINCT ON (train_code, train_date, location_code, location_order) *
                       FROM train_movements
                       WHERE fetched_at >= (NOW() AT TIME ZONE 'UTC') - %s * INTERVAL '1 second'
                       ORDER BY train_code, train_date, location_code, location_order,
                                fetched_at DESC, id DESC
                   ), unfinished AS (
                       SELECT train_code, train_date FROM latest
                       WHERE location_type = 'D' AND actual_arrival IS NULL
                   )
                   SELECT m.train_code, to_char(m.train_date, 'DD Mon YYYY'),
                          m.location_code, m.location_full_name, m.location_order,
                          m.location_type, m.train_origin, m.train_destination,
                          m.scheduled_arrival, m.scheduled_departure,
                          m.expected_arrival, m.expected_departure,
                          m.actual_arrival, m.actual_departure,
                          m.auto_arrival, m.auto_departure, m.stop_type,
                          EXTRACT(EPOCH FROM ((NOW() AT TIME ZONE 'UTC') - m.fetched_at))
                   FROM latest m JOIN unfinished u USING (train_code, train_date)""",
                (MOVEMENT_FOLLOWUP_SECONDS,),
            )
            rows = await cursor.fetchall()
        now = time.monotonic()
        for *values, age in rows:
            key = (values[0].strip(), values[1].strip())
            values[0], values[1] = key
            left_at = now - float(age)
            self.movement_trains[key] = max(
                self.movement_trains.get(key, left_at), left_at
            )
            if values[12] or values[13]:
                self.movement_timed.add(key)
            self.prev_movement_hashes[(*key, values[2], values[4])] = stable_hash(*values)
        logger.info("seeded %s movement follow-ups", len(self.movement_trains))

    async def fetch_all_train_movements(self):
        """fetch live journeys, then follow unfinished ones after they leave"""
        start = datetime.now()
        now = time.monotonic()
        live = set()
        live_error = None
        try:
            xml = await self.fetch_api("getCurrentTrainsXML")
            if not xml:
                raise ValueError("no trains")
            for train in parse_xml(xml):
                code = extract_text(train, "TrainCode").strip()
                date = extract_text(train, "TrainDate").strip()
                if code and date:
                    live.add((code, date))
        except Exception as error:
            live_error = str(error)

        for key in live:
            self.movement_trains[key] = None
        for key, left_at in list(self.movement_trains.items()):
            if key not in live and left_at is None:
                self.movement_trains[key] = now
            elif left_at is not None and now - left_at >= (
                MOVEMENT_FOLLOWUP_SECONDS if key in self.movement_timed
                else MOVEMENT_FOLLOWUP_UNTIMED_SECONDS
            ):
                del self.movement_trains[key]
        self.movement_timed &= self.movement_trains.keys()
        previous_pass, self._movement_pass_at = self._movement_pass_at, now
        waiting = {key: left_at for key, left_at in self.movement_trains.items() if left_at is not None}
        followed = [
            key for key, left_at in waiting.items()
            if left_at == now
            or (now - left_at) // MOVEMENT_FOLLOWUP_INTERVAL
            > (previous_pass - left_at) // MOVEMENT_FOLLOWUP_INTERVAL
        ]
        total = skipped = attempted = failed = 0
        finals_before = self._movement_finals_captured
        for code, date in [*live, *followed]:
            if self._shutdown.is_set():
                break
            is_live = (code, date) in live
            attempted += is_live
            try:
                count = await self._fetch_train_movements(code, date)
                if count == -1:
                    skipped += 1
                elif count > 0:
                    total += count
                elif is_live:
                    failed += 1
            except Exception as error:
                failed += is_live
                logger.debug(f"movement fetch error: {error}")

        await self.record_fetch(
            "getTrainMovementsXML", total,
            "failed" if live_error or (attempted and failed == attempted) else "success",
            live_error or (f"{failed}/{attempted} trains failed" if failed else None),
            duration_ms=elapsed_ms(start),
        )
        logger.info(
            "train movements: %s stops inserted, %s trains unchanged, "
            "%s of %s finished trains checked, %s finals captured",
            total, skipped, len(followed), len(waiting), self._movement_finals_captured - finals_before,
        )

    async def _fetch_train_movements(self, train_code: str, train_date: str) -> int:
        """store the changed stops of one journey.

        returns the number stored, -1 when nothing changed and 0 on failure.
        hashes normalise times to match restored database rows and are kept
        only after the commit, so a failed write is retried
        """
        xml = await self.fetch_api(
            "getTrainMovementsXML", {"TrainId": train_code, "TrainDate": train_date}
        )

        if not xml:
            return 0

        try:
            root = parse_xml(xml)

            pending_hashes: Dict[tuple[str, str, str, int], str] = {}
            count = 0
            final_arrived = False
            rows = []
            for movement in root:
                try:
                    values = movement_row(movement, train_date)
                except (ValueError, TypeError) as error:
                    logger.warning("invalid movement for %s: %s", train_code, error)
                    continue
                if values is not None:
                    rows.append(values)

            now = datetime.now(DUBLIN).replace(tzinfo=None)
            async with self.pool.connection() as conn:
                for values in drop_impossible_times(rows, now):
                    final_arrived |= values[5] == "D" and values[12] is not None
                    if values[12] or values[13]:
                        self.movement_timed.add((train_code, train_date))
                    fingerprint = stable_hash(
                        *values[:8],
                        *(day_time.fromisoformat(value) if value else None for value in values[8:14]),
                        *values[14:],
                    )
                    code, service_date, location_code, _, location_order, *_ = values
                    cache_key = (code, service_date, location_code, location_order)
                    previous = pending_hashes.get(
                        cache_key, self.prev_movement_hashes.get(cache_key)
                    )
                    if previous == fingerprint:
                        continue
                    await conn.execute(MOVEMENT_INSERT_SQL, values)
                    pending_hashes[cache_key] = fingerprint
                    count += 1
                await conn.commit()

            self.prev_movement_hashes.update(pending_hashes)
            if final_arrived and (train_code, train_date) in self.movement_trains:
                if count and self.movement_trains[(train_code, train_date)] is not None:
                    self._movement_finals_captured += 1
                del self.movement_trains[(train_code, train_date)]
            return count if count else -1

        except Exception as e:
            logger.error(f"train movements fetch failed for {train_code}: {e}")
            return 0

    async def cleanup_stale_hashes(self):
        """forget trains that have finished, or the dedup hashes grow without limit"""
        xml = await self.fetch_api("getCurrentTrainsXML")
        if not xml:
            return

        try:
            root = parse_xml(xml)
            active_keys = set()
            for train in root:
                code = extract_text(train, "TrainCode")
                date = extract_text(train, "TrainDate")
                if code and date:
                    active_keys.add(f"{code.strip()}:{date.strip()}")

            stale_keys = {
                key for key in self.prev_movement_hashes
                if f"{key[0]}:{key[1]}" not in active_keys
                and key[:2] not in self.movement_trains
            }
            for key in stale_keys:
                del self.prev_movement_hashes[key]

            active_codes = {key.split(":")[0] for key in active_keys}
            stale_hacon = set(self.prev_hacon_train_hashes.keys()) - active_codes
            for code in stale_hacon:
                del self.prev_hacon_train_hashes[code]

            stale_train_station_keys = set()
            for key in self.prev_train_at_station_hashes.keys():
                parts = key.split(":")
                if len(parts) == 3:
                    train_part = f"{parts[0]}:{parts[2]}"
                    if train_part not in active_keys:
                        stale_train_station_keys.add(key)

            for key in stale_train_station_keys:
                del self.prev_train_at_station_hashes[key]

            if stale_keys or stale_train_station_keys:
                logger.info(
                    f"cleaned {len(stale_keys)} stale movement hashes, "
                    f"{len(stale_train_station_keys)} stale station hashes, "
                    f"{len(self.prev_movement_hashes)} movement active, "
                    f"{len(self.prev_train_at_station_hashes)} station active"
                )
        except Exception as e:
            logger.debug(f"hash cleanup error: {e}")

    async def check_feed_health(self):
        """report feeds that stopped succeeding, and when they recover. only
        changes are reported, so an outage sends one alert, not one a minute.
        an alert the webhook didn't take is sent again on the next check"""
        ages: Dict[str, Optional[float]] = {}
        async with self.pool.connection() as conn:
            for endpoint in self.feed_thresholds:
                cursor = await conn.execute(
                    """SELECT EXTRACT(EPOCH FROM (NOW() AT TIME ZONE 'UTC') - max(fetched_at))
                       FROM fetch_history
                       WHERE endpoint = %s AND status = 'success'""",
                    (endpoint,),
                )
                row = await cursor.fetchone()
                ages[endpoint] = None if row is None or row[0] is None else float(row[0])
        stale = stale_feeds(
            ages, self.feed_thresholds, time.monotonic() - self._started_at
        )
        unsent: List[tuple[str, str]] = []
        for endpoint in sorted(self.feed_thresholds):
            previous = self._feed_health.get(endpoint, FeedHealth.HEALTHY)
            event = FeedEvent.STALE if endpoint in stale else FeedEvent.FRESH
            state = next_feed_health(previous, event)
            self._feed_health[endpoint] = state
            if state is FeedHealth.STALE_UNSENT:
                message = (
                    f"irish rail feed {endpoint} has had no successful fetch for "
                    f"{int(stale[endpoint] // 60)} min"
                )
                if previous is not state:
                    logger.error(message)
            elif state is FeedHealth.RECOVERED_UNSENT:
                message = f"irish rail feed {endpoint} is fetching again"
                if previous is not state:
                    logger.info(message)
            else:
                continue
            unsent.append((endpoint, message))

        if unsent and await self._send_feed_alert("\n".join(m for _, m in unsent)):
            for endpoint, _ in unsent:
                self._feed_health[endpoint] = next_feed_health(
                    self._feed_health[endpoint], FeedEvent.DELIVERED
                )

    async def _send_feed_alert(self, text: str) -> bool:
        """POST to the alert webhook. without one the log line is the alert"""
        if not self.feed_alert_url:
            return True
        try:
            async with self.session.post(
                self.feed_alert_url, data=text.encode()
            ) as response:
                if response.status < 300:
                    return True
                logger.warning(
                    f"feed alert webhook returned {response.status}, retrying next check"
                )
        except Exception as e:
            logger.warning(f"feed alert webhook failed: {e}, retrying next check")
        return False

    async def prune_fetch_history(self):
        """drop fetch log rows past the retention window, in batches so no
        single delete holds its locks for long"""
        deleted = 0
        while not self._shutdown.is_set():
            async with self.pool.connection() as conn:
                cursor = await conn.execute(
                    """DELETE FROM fetch_history WHERE id IN (
                           SELECT id FROM fetch_history
                           WHERE fetched_at < (NOW() AT TIME ZONE 'UTC') - %s * INTERVAL '1 day'
                           ORDER BY id
                           LIMIT %s
                       )""",
                    (FETCH_HISTORY_RETENTION_DAYS, FETCH_HISTORY_DELETE_BATCH),
                )
                await conn.commit()
            deleted += cursor.rowcount
            if cursor.rowcount < FETCH_HISTORY_DELETE_BATCH:
                break
        if deleted:
            logger.info(f"pruned {deleted} fetch_history rows")

    async def schedule_task(self, name: str, func, interval_seconds: int, *, fixed_rate=False,
                            clock_offset: Optional[float] = None):
        """run a function, wait the interval, repeat. an error only skips that run.

        with clock_offset the next run starts that many seconds after a clock multiple
        of the interval, and a run that overruns skips the starts it missed"""
        logger.info(f"starting task '{name}' every {interval_seconds}s")

        while not self._shutdown.is_set():
            started = time.monotonic()
            try:
                await func()
            except Exception as e:
                logger.error(f"task {name} error: {e}")

            try:
                delay = interval_seconds
                if clock_offset is not None:
                    delay -= (time.time() - clock_offset) % interval_seconds
                elif fixed_rate:
                    delay = max(1, delay - (time.monotonic() - started))
                await asyncio.wait_for(self._shutdown.wait(), timeout=delay)
                break
            except asyncio.TimeoutError:
                pass

        logger.info(f"task '{name}' stopped")

    async def run(self):
        await self.init()

        loop = asyncio.get_running_loop()
        self._install_signal_handlers(loop)

        try:
            logger.info("initializing stations...")
            await self.fetch_stations()

            tasks = [
                *(
                    asyncio.create_task(
                        self.schedule_task(
                            name, func, UPSTREAM_REFRESH_SECONDS,
                            clock_offset=POLL_AFTER_REFRESH_SECONDS,
                        )
                    )
                    for name, func in (
                        ("trains", self.fetch_trains),
                        ("hacon", self.fetch_hacon),
                        ("boards", self.fetch_all_station_boards),
                    )
                ),
                asyncio.create_task(
                    self.schedule_task("movements", self.fetch_all_train_movements, 60)
                ),
                asyncio.create_task(
                    self.schedule_task("stations", self.fetch_stations, 86400)
                ),
                asyncio.create_task(
                    self.schedule_task(
                        "hash-cleanup", self.cleanup_stale_hashes, HASH_CLEANUP_INTERVAL
                    )
                ),
                asyncio.create_task(
                    self.schedule_task(
                        "history-rollups",
                        partial(refresh_delay_history_rollups, self.pool),
                        300,
                    )
                ),
                asyncio.create_task(
                    self.schedule_task(
                        "fetch-history-retention", self.prune_fetch_history, 3600
                    )
                ),
                asyncio.create_task(
                    self.schedule_task(
                        "feed-health", self.check_feed_health, FEED_HEALTH_INTERVAL
                    )
                ),
                asyncio.create_task(
                    self.schedule_task(
                        "alert-impacts", partial(compute_alert_impacts, self.pool), 900
                    )
                ),
                asyncio.create_task(
                    self.schedule_task(
                        "rail-segments", partial(rollup_rail_segments, self.pool), 3600
                    )
                ),
                asyncio.create_task(
                    self.schedule_task(
                        "arrival-ranges", partial(refresh_arrival_ranges, self.pool), 3600
                    )
                ),
                asyncio.create_task(
                    self.schedule_task("rail-calls", partial(rollup_rail_calls, self.pool), 3600)
                ),
                asyncio.create_task(
                    self.schedule_task(
                        "trip-alerts", partial(check_trip_alerts, self.pool, self.feed_thresholds),
                        60, fixed_rate=True
                    )
                ),
                asyncio.create_task(
                    self.schedule_task("trip-alert-retention", partial(expire_trip_alerts, self.pool), 3600)
                ),
                asyncio.create_task(
                    self.schedule_task(
                        "rail-timetable", RailTimetable(self.pool, self.session).refresh, 21600
                    )
                ),
            ]

            if self.notices:
                tasks.append(
                    asyncio.create_task(
                        self.schedule_task(
                            "service-alerts", self.notices.fetch_service_alerts, 120
                        )
                    )
                )

            if self.context:
                context = self.context
                for name, func, interval in (
                    ("weather-live", context.fetch_live_weather, 1800),
                    ("weather-warnings", context.fetch_weather_warnings, 600),
                    # one station per run, a 304 when its file hasn't changed
                    ("weather-archive", context.import_weather_archive, 600),
                    ("tii-sites", context.refresh_tii_sites, 3600),
                    ("tii-weekly", context.refresh_tii_weekly, 3600),
                    ("tii-yearly", context.refresh_tii_yearly, 3600),
                    ("tii-bulk", context.backfill_tii_daily_class, 3600),
                ):
                    tasks.append(asyncio.create_task(self.schedule_task(name, func, interval)))

            logger.info("daemon running - all tasks started")
            await asyncio.gather(*tasks)

        except Exception as e:
            logger.error(f"daemon error: {e}")
        finally:
            await self.close()


async def main():
    db_url = os.environ["DATABASE_URL"]

    daemon = IrishRailDaemon(db_url)
    await daemon.run()


if __name__ == "__main__":
    asyncio.run(main())
