"""Download the static GTFS ZIP and keep copies of it."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO, cast

from bus.common import UTC

logger = logging.getLogger(__name__)

MAX_STATIC_DOWNLOAD_BYTES = 1_000_000_000


def archive_static_feed(
    directory: Path, gtfs_url: str, feed_file: BinaryIO, content_sha256: str
) -> None:
    """Keep each imported ZIP and atomically update the source's latest copy."""
    directory.mkdir(parents=True, exist_ok=True)
    versions_directory = directory / "versions"
    versions_directory.mkdir(parents=True, exist_ok=True)
    version_destination = versions_directory / f"{content_sha256}.zip"
    source_key = hashlib.sha256(gtfs_url.encode()).hexdigest()
    destination = directory / f"{source_key}.zip"
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=directory, suffix=".tmp", delete=False
        ) as output:
            temporary_path = Path(output.name)
            feed_file.seek(0)
            shutil.copyfileobj(feed_file, output, length=1024 * 1024)
            output.flush()
            os.fsync(output.fileno())
        try:
            os.link(temporary_path, version_destination)
        except FileExistsError:
            temporary_path.unlink()
            os.link(version_destination, temporary_path)
        os.replace(temporary_path, destination)
    finally:
        feed_file.seek(0)
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


async def download_static_feed(
    session: Any, gtfs_url: str
) -> tuple[BinaryIO, str, datetime, int]:
    last_error: Exception | None = None
    for attempt in range(1, 4):
        spool = tempfile.SpooledTemporaryFile(max_size=16 * 1024 * 1024, mode="w+b")
        digest = hashlib.sha256()
        byte_count = 0
        try:
            async with session.get(gtfs_url) as response:
                if response.status != 200:
                    raise RuntimeError(
                        f"static GTFS returned HTTP {response.status}"
                    )
                if (
                    response.content_length is not None
                    and response.content_length > MAX_STATIC_DOWNLOAD_BYTES
                ):
                    raise RuntimeError(
                        "static GTFS exceeds the download size limit"
                    )

                async for chunk in response.content.iter_chunked(1024 * 1024):
                    byte_count += len(chunk)
                    if byte_count > MAX_STATIC_DOWNLOAD_BYTES:
                        raise RuntimeError(
                            "static GTFS exceeds the download size limit"
                        )
                    digest.update(chunk)
                    spool.write(chunk)

            if byte_count == 0:
                raise RuntimeError("static GTFS response was empty")
            spool.seek(0)
            return (
                cast(BinaryIO, spool),
                digest.hexdigest(),
                datetime.now(tz=UTC),
                byte_count,
            )
        except Exception as error:
            spool.close()
            last_error = error
            logger.warning(
                "static GTFS download failed on attempt %s/3: %s", attempt, error
            )
            if attempt < 3:
                await asyncio.sleep(2 ** (attempt - 1))

    raise RuntimeError(
        "static GTFS download failed after three attempts"
    ) from last_error
