"""Collect service notices from connect.irishrail.ie."""

import asyncio
import json
import logging
import os
import re
import time
from datetime import datetime
from typing import Dict, Optional

import aiohttp

from rail.parsing import elapsed_ms, stable_hash

logger = logging.getLogger(__name__)

# the notices API key is public browser config. Read it from the Irish Rail
# homepage so key rotation does not require a deploy. Keep notice data private
# because the site's terms restrict copying its content
# ADR-0005
RAIL_NOTICES_ENABLED = os.getenv("RAIL_NOTICES", "1") == "1"
# back off after refusals or outages so the poller does not keep retrying on schedule
CONNECT_BACKOFF_START_SECONDS = 600
CONNECT_BACKOFF_MAX_SECONDS = 6 * 3600
CONNECT_BASE_URL = "https://connect.irishrail.ie"
CONNECT_KEY_PAGE = "https://www.irishrail.ie/en-ie/"
_CONNECT_KEY_RE = re.compile(r'apiKey:"([A-Za-z0-9_-]{16,})"')

_ALERT_CATEGORY_RULES = (
    # lift notices often blame works, they are still accessibility
    ("accessibility", re.compile(r"\blifts?\b|escalator", re.I)),
    (
        "disruption",
        re.compile(
            r"cancel|suspend|no (?:train )?services?|bus transfer|replacement bus"
            r"|disrupt|line (?:is )?(?:closed|blocked)",
            re.I,
        ),
    ),
    ("delay", re.compile(r"\bdelay|\blate\b|\+\s*\d+\s*min", re.I)),
    ("works", re.compile(r"\bworks\b|engineering|closure", re.I)),
    ("capacity", re.compile(r"capacity", re.I)),
    ("booking", re.compile(r"\bbook|ticket", re.I)),
)


def classify_service_alert(head: str, body: str) -> str:
    for text in (head, body):
        for category, pattern in _ALERT_CATEGORY_RULES:
            if pattern.search(text):
                return category
    return "other"


def parse_service_alert(raw) -> Optional[Dict]:
    """skip unusable items and keep Dublin times local until the insert"""
    if not isinstance(raw, dict):
        return None
    head, body = raw.get("head"), raw.get("text")
    if not isinstance(head, str) or not isinstance(body, str | None):
        return None
    head, body = head.strip(), (body or "").strip()
    list_fields = ("locationCodes", "products", "eventStops")
    if not head or any(not isinstance(raw.get(key), list | None) for key in list_fields):
        return None
    try:
        starts, ends = (
            datetime.fromisoformat(raw.get(key)).isoformat(timespec="minutes") for key in ("start", "end")
        )
    except (TypeError, ValueError):
        return None

    codes = sorted(
        {c.strip().upper() for c in raw.get("locationCodes") or [] if isinstance(c, str) and c.strip()}
    )
    products = sorted({p for p in raw.get("products") or [] if isinstance(p, str)})
    stops = [s for s in raw.get("eventStops") or [] if isinstance(s, dict)]
    stops_json = json.dumps(stops, sort_keys=True)

    return {
        # identity survives body edits so a revised notice updates in place
        "alert_key": stable_hash("\x1f".join([head, starts, ",".join(codes)])),
        "head": head,
        "body": body,
        "category": classify_service_alert(head, body),
        "starts_local": starts,
        "ends_local": ends,
        "location_codes": codes,
        "products": products,
        "event_stops": stops_json,
        "content_hash": stable_hash(
            "\x1f".join([head, body, starts, ends, ",".join(codes), ",".join(products), stops_json])
        ),
    }


class RailNotices:
    def __init__(self, pool, session: aiohttp.ClientSession, record_fetch):
        self.pool = pool
        self.session = session
        self.record_fetch = record_fetch
        self._connect_api_key: Optional[str] = None
        self._connect_backoff_seconds = 0
        self._connect_blocked_until = 0.0

    async def _refresh_connect_api_key(self) -> Optional[str]:
        async with self.session.get(CONNECT_KEY_PAGE) as resp:
            if resp.status != 200:
                logger.warning(f"connect key page: status {resp.status}")
                return None
            match = _CONNECT_KEY_RE.search(await resp.text())
        if not match:
            logger.warning("connect key not found on irishrail.ie homepage")
            return None
        self._connect_api_key = match.group(1)
        return self._connect_api_key

    def _connect_back_off(self, retry_after: Optional[str] = None) -> None:
        self._connect_backoff_seconds = min(
            max(self._connect_backoff_seconds * 2, CONNECT_BACKOFF_START_SECONDS),
            CONNECT_BACKOFF_MAX_SECONDS,
        )
        wait = self._connect_backoff_seconds
        if retry_after and retry_after.isdigit():
            wait = max(wait, int(retry_after))
        self._connect_blocked_until = time.monotonic() + wait
        logger.warning(f"connect.irishrail.ie backing off for {wait}s")

    async def fetch_connect_json(self, path: str):
        """GET a connect.irishrail.ie path. re-reads the key once on 401/403,
        then backs off on any refusal or outage instead of retrying every poll"""
        if time.monotonic() < self._connect_blocked_until:
            return None
        for attempt in range(2):
            key = self._connect_api_key
            if key is None or attempt == 1:
                key = await self._refresh_connect_api_key()
            if key is None:
                self._connect_back_off()
                return None
            async with self.session.get(
                f"{CONNECT_BASE_URL}{path}",
                headers={"x-api-key": key, "Accept": "application/json"},
            ) as resp:
                if resp.status in (401, 403):
                    continue
                if resp.status != 200:
                    logger.warning(f"connect {path}: status {resp.status}")
                    self._connect_back_off(resp.headers.get("Retry-After"))
                    return None
                payload = await resp.json(content_type=None)
                self._connect_backoff_seconds = 0
                return payload
        self._connect_back_off()
        return None

    async def fetch_service_alerts(self):
        if time.monotonic() < self._connect_blocked_until:
            return
        start = datetime.now()
        try:
            payload = await self.fetch_connect_json("/realtime/messages")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
            self._connect_back_off()
            await self.record_fetch("connect/messages", 0, "failed", str(e)[:200])
            return
        if not isinstance(payload, list):
            await self.record_fetch("connect/messages", 0, "failed", "unexpected payload")
            return

        alerts = {}
        for raw in payload:
            row = parse_service_alert(raw)
            if row:
                alerts[row["alert_key"]] = row

        if alerts:
            async with self.pool.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.executemany(
                        """INSERT INTO rail_service_alerts (
                               alert_key, head, body, category, starts_at, ends_at,
                               location_codes, products, event_stops, content_hash
                           ) VALUES (
                               %(alert_key)s, %(head)s, %(body)s, %(category)s,
                               %(starts_local)s::timestamp AT TIME ZONE 'Europe/Dublin',
                               %(ends_local)s::timestamp AT TIME ZONE 'Europe/Dublin',
                               %(location_codes)s, %(products)s, %(event_stops)s::jsonb,
                               %(content_hash)s
                           )
                           ON CONFLICT (alert_key) DO UPDATE SET
                               last_seen = NOW(),
                               body = EXCLUDED.body,
                               category = EXCLUDED.category,
                               ends_at = EXCLUDED.ends_at,
                               products = EXCLUDED.products,
                               event_stops = EXCLUDED.event_stops,
                               content_hash = EXCLUDED.content_hash,
                               revisions = rail_service_alerts.revisions
                                   + (rail_service_alerts.content_hash <> EXCLUDED.content_hash)::int,
                               -- an edit, or reappearing after a gap (republished, or the
                               -- daemon was down), means the measured window was wrong
                               impact_computed_at = CASE
                                   WHEN rail_service_alerts.content_hash <> EXCLUDED.content_hash
                                     OR rail_service_alerts.last_seen < NOW() - INTERVAL '10 minutes'
                                   THEN NULL
                                   ELSE rail_service_alerts.impact_computed_at
                               END""",
                        list(alerts.values()),
                    )
                await conn.commit()

        duration = elapsed_ms(start)
        await self.record_fetch("connect/messages", len(alerts), "success", duration_ms=duration)
