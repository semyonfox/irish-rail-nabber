#!/usr/bin/env python3
"""Collect NTA static GTFS and GTFS-Realtime bus updates.

The static feed is the identity boundary for realtime data. NTA may change
route, trip, and stop IDs whenever it publishes a new feed, so every imported
row and every realtime observation carries the matching feed version ID.

Runtime configuration:

* DATABASE_URL: PostgreSQL connection string (required)
* NTA_API_KEY: key sent only in the ``x-api-key`` request header (optional)
* NTA_GTFS_URL: static GTFS ZIP URL
* NTA_TRIP_UPDATES_URL: NTA v2 TripUpdates JSON URL
* NTA_VEHICLES_URL: NTA v2 Vehicles JSON URL
* NTA_GTFSR_URL: legacy name for the TripUpdates URL
* NTA_ALERTS_URL: NTA v2 Alerts JSON URL, polled at most every 10 minutes
* BUS_GTFS_ARCHIVE_DIRECTORY: optional directory for imported ZIP versions
* BUS_STATIC_REFRESH_SECONDS: static refresh period, default 86400
* BUS_REALTIME_INTERVAL_SECONDS: realtime period, clamped to at least 60
* BUS_WRITE_LEGACY_STOP_UPDATES: optional rollback write to the old table, default 0

This file holds the schedule, the dedup state and the command line. Parsing, storing,
the static import and cleanup live in bus/.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import time
import zipfile
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import FrameType
from typing import Any, BinaryIO

import aiohttp
from psycopg_pool import AsyncConnectionPool

from bus.alerts import parse_service_alerts, store_service_alerts
from bus.cleanup import prune_working_tables
from bus.common import FEED_SOURCE, STATIC_IMPORT_LOCK, UTC, FeedFormatError
from bus.filtering import ActiveBusIds, filter_bus_realtime_feed, load_active_bus_ids
from bus.gtfs_archive import select_static_feed_file
from bus.rail_cancellations import store_rail_cancellations
from bus.realtime import (
    ParsedStopUpdate,
    ParsedTripFreshness,
    ParsedVehiclePosition,
    parse_realtime_feed,
)
from bus.schedule import RATE_LIMIT_SAFETY_SECONDS, reserve_realtime_request
from bus.settings import (
    DEFAULT_ALERTS_URL,
    DEFAULT_GTFS_URL,
    DEFAULT_STATIC_REFRESH_SECONDS,
    DEFAULT_TRIP_UPDATES_URL,
    DEFAULT_VEHICLES_URL,
    MIN_REALTIME_INTERVAL_SECONDS,
    alerts_url_from_environment,
    binary_environment,
    positive_int_environment,
    trip_updates_url_from_environment,
    vehicles_url_from_environment,
)
from bus.static_files import archive_static_feed, download_static_feed
from bus.static_import import (
    StaticImportResult,
    activate_version,
    find_imported_version,
    load_new_version,
    restore_version,
)
from bus.trip_updates import load_live_hashes, store_trip_updates
from bus.vehicles import store_vehicle_positions

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)

MAX_REALTIME_DOWNLOAD_BYTES = 64 * 1024 * 1024

UPDATE_HASH_CACHE_MAX_AGE = timedelta(minutes=15)


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1_000)


class NtaBusDaemon:
    def __init__(
        self,
        database_url: str,
        *,
        api_key: str | None = None,
        gtfs_url: str = DEFAULT_GTFS_URL,
        trip_updates_url: str = DEFAULT_TRIP_UPDATES_URL,
        vehicles_url: str = DEFAULT_VEHICLES_URL,
        alerts_url: str | None = DEFAULT_ALERTS_URL,
        static_refresh_seconds: int = DEFAULT_STATIC_REFRESH_SECONDS,
        realtime_interval_seconds: int = MIN_REALTIME_INTERVAL_SECONDS,
        write_legacy_stop_updates: bool = False,
        archive_directory: str | None = None,
    ) -> None:
        self.database_url = database_url
        self.api_key = api_key.strip() if api_key and api_key.strip() else None
        self.gtfs_url = gtfs_url
        self.archive_directory = Path(archive_directory) if archive_directory else None
        self.trip_updates_url = trip_updates_url
        self.vehicles_url = vehicles_url
        self.alerts_url = alerts_url
        self.static_refresh_seconds = max(60, static_refresh_seconds)
        self.realtime_interval_seconds = max(
            MIN_REALTIME_INTERVAL_SECONDS, realtime_interval_seconds
        )
        self.write_legacy_stop_updates = write_legacy_stop_updates
        self.pool: Any = None
        self.session: Any = None
        self._shutdown = asyncio.Event()
        self._feed_lock = asyncio.Lock()
        self._realtime_lock = asyncio.Lock()
        self._previous_update_hashes: dict[tuple[object, ...], str] = {}
        self._previous_update_feed: int | None = None
        self._previous_update_at: datetime | None = None
        self._previous_vehicle_hashes: dict[tuple[int, str], str] = {}
        self._active_bus_ids_cache: ActiveBusIds | None = None

        if realtime_interval_seconds < MIN_REALTIME_INTERVAL_SECONDS:
            logger.warning(
                "BUS_REALTIME_INTERVAL_SECONDS=%s is below NTA fair use; using 60s",
                realtime_interval_seconds,
            )

    async def init(self) -> None:
        pool = AsyncConnectionPool(
            self.database_url,
            min_size=1,
            max_size=4,
            timeout=30,
            open=False,
        )
        self.pool = pool
        try:
            await pool.open()
            self.session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=300, connect=20, sock_read=90),
                headers={"User-Agent": "irish-rail-nabber-bus/1.0"},
            )
        except BaseException:
            await pool.close()
            self.pool = None
            raise
        logger.info("NTA bus daemon initialized")

    async def close(self) -> None:
        try:
            if self.session is not None:
                await self.session.close()
        finally:
            self.session = None
            if self.pool is not None:
                await self.pool.close()
            self.pool = None
        logger.info("NTA bus daemon stopped")

    def _handle_signal(self, received_signal: signal.Signals) -> None:
        logger.info("received %s, stopping", received_signal.name)
        self._shutdown.set()

    def _install_signal_handlers(self) -> None:
        loop = asyncio.get_running_loop()
        for handled_signal in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(
                    handled_signal, self._handle_signal, handled_signal
                )
            except NotImplementedError:

                def fallback_handler(
                    _signum: int,
                    _frame: FrameType | None,
                    signal_to_handle: signal.Signals = handled_signal,
                ) -> None:
                    self._handle_signal(signal_to_handle)

                signal.signal(handled_signal, fallback_handler)

    async def record_fetch(
        self,
        endpoint: str,
        record_count: int,
        status: str,
        *,
        error: str | None = None,
        duration_ms: int = 0,
    ) -> None:
        try:
            async with self.pool.connection() as connection:
                await connection.execute(
                    """INSERT INTO fetch_history
                       (endpoint, record_count, status, error_msg, duration_ms,
                        fetched_at)
                       VALUES (%s, %s, %s, %s, %s, NOW())""",
                    (endpoint, record_count, status, error, duration_ms),
                )
                await connection.commit()
        except Exception as fetch_error:
            logger.warning("could not record bus fetch: %s", fetch_error)

    def _archive_static_feed(self, feed_file: BinaryIO, content_sha256: str) -> None:
        if self.archive_directory is not None:
            archive_static_feed(
                self.archive_directory, self.gtfs_url, feed_file, content_sha256
            )

    async def _download_static_feed(self) -> tuple[BinaryIO, str, datetime, int]:
        if self.session is None:
            raise RuntimeError("daemon has not been initialized")
        return await download_static_feed(self.session, self.gtfs_url)

    async def _activate_existing_version(
        self, content_sha256: str
    ) -> StaticImportResult | None:
        async with self.pool.connection() as connection:
            async with connection.transaction():
                await connection.execute(
                    "SELECT pg_advisory_xact_lock(hashtext(%s))", (STATIC_IMPORT_LOCK,)
                )
                version = await find_imported_version(connection, content_sha256)
                if version is None:
                    return None

                # keep inactive feed identities, but prune their stop times and shape points
                version_id, has_stop_times, has_shapes = version
                if not has_stop_times or not has_shapes:
                    return None

                pruned = await self._activate_version_and_prune_stop_times(
                    connection, version_id
                )
                return StaticImportResult(
                    version_id,
                    imported=False,
                    row_count=0,
                    pruned_stop_times=pruned,
                )

    async def _activate_version_and_prune_stop_times(
        self, connection: Any, version_id: int
    ) -> int:
        return await activate_version(connection, version_id)

    async def _import_static_feed(
        self,
        feed_file: BinaryIO,
        content_sha256: str,
        downloaded_at: datetime,
    ) -> StaticImportResult:
        existing = await self._activate_existing_version(content_sha256)
        if existing is not None:
            return existing

        selection = await asyncio.to_thread(select_static_feed_file, feed_file)
        feed_file.seek(0)
        with zipfile.ZipFile(feed_file) as archive:
            async with self.pool.connection() as connection:
                async with connection.transaction():
                    await connection.execute(
                        "SELECT pg_advisory_xact_lock(hashtext(%s))",
                        (STATIC_IMPORT_LOCK,),
                    )
                    # another process may have imported it while this one was reading
                    version = await find_imported_version(connection, content_sha256)
                    if version is None:
                        result = await load_new_version(
                            connection, archive, selection, content_sha256, downloaded_at
                        )
                    else:
                        result = await restore_version(
                            connection, archive, selection, version
                        )
                    pruned = await self._activate_version_and_prune_stop_times(
                        connection, result.feed_version_id
                    )
                    return replace(result, pruned_stop_times=pruned)

    async def refresh_static_feed(self) -> None:
        started = time.monotonic()
        async with self._feed_lock:
            feed_file: BinaryIO | None = None
            try:
                (
                    feed_file,
                    content_hash,
                    downloaded_at,
                    byte_count,
                ) = await self._download_static_feed()
                result = await self._import_static_feed(
                    feed_file, content_hash, downloaded_at
                )
                await asyncio.to_thread(
                    self._archive_static_feed, feed_file, content_hash
                )
                duration_ms = _elapsed_ms(started)
                status = "success" if result.imported else "skipped"
                await self.record_fetch(
                    "nta_static_gtfs",
                    result.row_count,
                    status,
                    duration_ms=duration_ms,
                )
                self._previous_update_hashes = {
                    key: value
                    for key, value in self._previous_update_hashes.items()
                    if key[0] == result.feed_version_id
                }
                self._previous_vehicle_hashes = {
                    key: value
                    for key, value in self._previous_vehicle_hashes.items()
                    if key[0] == result.feed_version_id
                }
                if (
                    self._active_bus_ids_cache is not None
                    and self._active_bus_ids_cache.feed_version_id
                    != result.feed_version_id
                ):
                    self._active_bus_ids_cache = None
                if result.imported:
                    logger.info(
                        "static GTFS version %s imported from %s bytes: "
                        "%s agencies, %s routes, %s stops, %s trips, "
                        "%s stop times, %s shape points",
                        result.feed_version_id,
                        byte_count,
                        result.agencies,
                        result.routes,
                        result.stops,
                        result.trips,
                        result.stop_times,
                        result.shape_points,
                    )
                else:
                    logger.info(
                        "static GTFS unchanged; feed version %s remains active",
                        result.feed_version_id,
                    )
                if result.pruned_stop_times:
                    logger.info(
                        "pruned %s stop times belonging to inactive static feeds",
                        result.pruned_stop_times,
                    )
            except Exception as error:
                duration_ms = _elapsed_ms(started)
                logger.error("static GTFS refresh failed: %s", error)
                await self.record_fetch(
                    "nta_static_gtfs",
                    0,
                    "failed",
                    error=str(error),
                    duration_ms=duration_ms,
                )
            finally:
                if feed_file is not None:
                    feed_file.close()

    async def _active_feed_version_id(self) -> int | None:
        async with self.pool.connection() as connection:
            cursor = await connection.execute(
                """SELECT id
                   FROM transit_feed_versions
                   WHERE source = %s AND is_active = TRUE AND imported_at IS NOT NULL
                   ORDER BY imported_at DESC, id DESC
                   LIMIT 1""",
                (FEED_SOURCE,),
            )
            row = await cursor.fetchone()
            return int(row[0]) if row is not None else None

    async def _load_active_bus_ids(self, feed_version_id: int) -> ActiveBusIds:
        cached = self._active_bus_ids_cache
        if cached is not None and cached.feed_version_id == feed_version_id:
            return cached

        loaded = await load_active_bus_ids(self.pool, feed_version_id)
        self._active_bus_ids_cache = loaded
        logger.info(
            "cached active bus IDs for feed %s: %s routes, %s trips",
            feed_version_id,
            len(loaded.route_ids),
            len(loaded.trip_routes),
        )
        return loaded

    async def _read_limited_response(self, response: Any, limit: int) -> bytes:
        if response.content_length is not None and response.content_length > limit:
            raise RuntimeError("GTFS-Realtime response exceeds the size limit")
        chunks: list[bytes] = []
        byte_count = 0
        async for chunk in response.content.iter_chunked(256 * 1024):
            byte_count += len(chunk)
            if byte_count > limit:
                raise RuntimeError("GTFS-Realtime response exceeds the size limit")
            chunks.append(chunk)
        return b"".join(chunks)

    async def _reserve_realtime_request(self) -> str | None:
        return await reserve_realtime_request(
            self.pool, self.realtime_interval_seconds, alerts_enabled=bool(self.alerts_url)
        )

    async def _fetch_realtime_payload(self, url: str) -> bytes:
        if self.session is None:
            raise RuntimeError("daemon has not been initialized")

        headers = {
            "x-api-key": self.api_key,
            "Accept": "application/json",
        }
        timeout = aiohttp.ClientTimeout(total=30, connect=10, sock_read=20)
        async with self.session.get(url, headers=headers, timeout=timeout) as response:
            if response.status != 200:
                raise RuntimeError(f"GTFS-Realtime returned HTTP {response.status}")
            return await self._read_limited_response(response, MAX_REALTIME_DOWNLOAD_BYTES)

    async def _insert_trip_updates(
        self,
        feed_version_id: int,
        updates: Sequence[ParsedStopUpdate],
        trip_freshness: Sequence[ParsedTripFreshness],
        fetched_at: datetime,
    ) -> int:
        if (
            self._previous_update_feed != feed_version_id
            or self._previous_update_at is None
            or fetched_at - self._previous_update_at >= UPDATE_HASH_CACHE_MAX_AGE
        ):
            self._previous_update_hashes = await load_live_hashes(
                self.pool, feed_version_id
            )
            self._previous_update_feed = feed_version_id

        current: dict[tuple[object, ...], ParsedStopUpdate] = {
            (feed_version_id, *update.state_key): update for update in updates
        }
        changed = [
            update
            for key, update in current.items()
            if self._previous_update_hashes.get(key) != update.update_hash
        ]
        if current or trip_freshness:
            await store_trip_updates(
                self.pool,
                feed_version_id,
                tuple(current.values()),
                changed,
                trip_freshness,
                fetched_at,
                write_legacy=self.write_legacy_stop_updates,
            )

        self._previous_update_hashes = {
            key: update.update_hash for key, update in current.items()
        }
        self._previous_update_at = fetched_at
        return len(changed)

    async def _upsert_vehicle_positions(
        self,
        feed_version_id: int,
        positions: Sequence[ParsedVehiclePosition],
        fetched_at: datetime,
    ) -> int:
        current = {
            (feed_version_id, position.vehicle_instance_key): position
            for position in positions
        }
        changed_count = sum(
            self._previous_vehicle_hashes.get(key) != position.update_hash
            for key, position in current.items()
        )
        await store_vehicle_positions(
            self.pool, feed_version_id, tuple(current.values()), fetched_at
        )
        self._previous_vehicle_hashes = {
            key: position.update_hash for key, position in current.items()
        }
        return changed_count

    async def poll_realtime(self) -> None:
        """Poll exactly one NTA realtime feed after the shared reservation."""

        if self.api_key is None:
            return

        started = time.monotonic()
        endpoint = "nta_realtime"
        async with self._realtime_lock:
            try:
                feed_version_id = await self._active_feed_version_id()
                if feed_version_id is None:
                    raise RuntimeError("no imported static GTFS version is active")
                bus_ids = await self._load_active_bus_ids(feed_version_id)
                feed_name = await self._reserve_realtime_request()
                if feed_name is None:
                    logger.info(
                        "GTFS-Realtime request not due according to shared rate limit"
                    )
                    return

                endpoint = f"nta_{feed_name}"
                if feed_name == "alerts" and self.alerts_url:
                    payload = await self._fetch_realtime_payload(self.alerts_url)
                    alerts = parse_service_alerts(payload)
                    stored = await store_service_alerts(
                        self.pool, feed_version_id, alerts
                    )
                    await self.record_fetch(
                        endpoint,
                        stored,
                        "success",
                        duration_ms=_elapsed_ms(started),
                    )
                    logger.info("GTFS-Realtime alerts: %s live", stored)
                    return
                url = (
                    self.trip_updates_url
                    if feed_name == "trip_updates"
                    else self.vehicles_url
                )
                payload = await self._fetch_realtime_payload(url)
                fetched_at = datetime.now(tz=UTC)
                parsed_feed = parse_realtime_feed(payload)
                if parsed_feed.incrementality != "FULL_DATASET":
                    raise FeedFormatError(
                        "NTA GTFS-Realtime must be a FULL_DATASET feed; "
                        f"received {parsed_feed.incrementality!r}"
                )
                bus_feed = filter_bus_realtime_feed(parsed_feed, bus_ids)
                if feed_name == "trip_updates":
                    changed = await self._insert_trip_updates(
                        feed_version_id,
                        bus_feed.stop_updates,
                        bus_feed.trip_freshness,
                        fetched_at,
                    )
                    try:
                        async with asyncio.timeout(5):
                            await store_rail_cancellations(
                                self.pool, parsed_feed.trip_freshness, fetched_at
                            )
                    except Exception as error:
                        logger.warning("rail cancellations unavailable: %s", error)
                    accepted_count = len(bus_feed.stop_updates)
                    source_count = len(parsed_feed.stop_updates)
                    kind = "bus stop updates"
                else:
                    changed = await self._upsert_vehicle_positions(
                        feed_version_id,
                        bus_feed.vehicle_positions,
                        fetched_at,
                    )
                    accepted_count = len(bus_feed.vehicle_positions)
                    source_count = len(parsed_feed.vehicle_positions)
                    kind = "bus vehicles"
                duration_ms = _elapsed_ms(started)
                await self.record_fetch(
                    endpoint,
                    changed,
                    "success",
                    duration_ms=duration_ms,
                )
                logger.info(
                    "GTFS-Realtime %s: %s/%s %s, %s changed",
                    feed_name,
                    accepted_count,
                    source_count,
                    kind,
                    changed,
                )
            except Exception as error:
                duration_ms = _elapsed_ms(started)
                logger.error("GTFS-Realtime poll failed: %s", error)
                await self.record_fetch(
                    endpoint,
                    0,
                    "failed",
                    error=str(error),
                    duration_ms=duration_ms,
                )

    async def prune_working_tables(self) -> None:
        await prune_working_tables(self.pool)

    async def schedule_task(
        self,
        name: str,
        function: Any,
        interval_seconds: int,
        *,
        initial_delay: bool = False,
    ) -> None:
        logger.info("starting %s task every %ss", name, interval_seconds)
        if initial_delay:
            try:
                await asyncio.wait_for(self._shutdown.wait(), timeout=interval_seconds)
                return
            except asyncio.TimeoutError:
                pass

        while not self._shutdown.is_set():
            try:
                await function()
            except Exception as error:
                logger.error("%s task failed: %s", name, error)

            try:
                await asyncio.wait_for(self._shutdown.wait(), timeout=interval_seconds)
            except asyncio.TimeoutError:
                continue
            break

    async def run(self) -> None:
        startup_task: asyncio.Task[None] | None = None
        shutdown_waiter: asyncio.Task[bool] | None = None
        workers: list[asyncio.Task[None]] = []
        try:
            await self.init()
            self._install_signal_handlers()
            has_active_feed = await self._active_feed_version_id() is not None
            startup_task = asyncio.create_task(self.refresh_static_feed())
            shutdown_waiter = asyncio.create_task(self._shutdown.wait())
            if not has_active_feed:
                completed, _pending = await asyncio.wait(
                    (startup_task, shutdown_waiter),
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if shutdown_waiter in completed:
                    return

                await startup_task
                startup_task = None
                if self._shutdown.is_set():
                    return

            workers = [
                asyncio.create_task(
                    self.schedule_task(
                        "static GTFS",
                        self.refresh_static_feed,
                        self.static_refresh_seconds,
                        initial_delay=True,
                    )
                )
            ]
            if self.api_key is None:
                logger.info("NTA_API_KEY is absent; running in static-only mode")
            else:
                workers.append(
                    asyncio.create_task(
                        self.schedule_task(
                            "GTFS-Realtime",
                            self.poll_realtime,
                            self.realtime_interval_seconds
                            + RATE_LIMIT_SAFETY_SECONDS,
                        )
                    )
                )
                workers.append(
                    asyncio.create_task(
                        self.schedule_task(
                            "bus working-table cleanup",
                            self.prune_working_tables,
                            300,
                            initial_delay=True,
                        )
                    )
                )
            await shutdown_waiter
        finally:
            tasks = [
                task for task in (startup_task, shutdown_waiter, *workers)
                if task is not None
            ]
            for task in tasks:
                if not task.done():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            await self.close()


async def main() -> None:
    daemon = NtaBusDaemon(
        os.environ["DATABASE_URL"],
        api_key=os.getenv("NTA_API_KEY"),
        archive_directory=os.getenv("BUS_GTFS_ARCHIVE_DIRECTORY"),
        gtfs_url=os.getenv("NTA_GTFS_URL", DEFAULT_GTFS_URL),
        trip_updates_url=trip_updates_url_from_environment(),
        vehicles_url=vehicles_url_from_environment(),
        alerts_url=alerts_url_from_environment(),
        static_refresh_seconds=positive_int_environment(
            "BUS_STATIC_REFRESH_SECONDS", DEFAULT_STATIC_REFRESH_SECONDS
        ),
        realtime_interval_seconds=positive_int_environment(
            "BUS_REALTIME_INTERVAL_SECONDS", MIN_REALTIME_INTERVAL_SECONDS
        ),
        write_legacy_stop_updates=binary_environment(
            "BUS_WRITE_LEGACY_STOP_UPDATES", False
        ),
    )
    await daemon.run()


if __name__ == "__main__":
    asyncio.run(main())
