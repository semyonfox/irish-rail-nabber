"""Parse and store service alerts."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from bus.identity import stable_payload_hash
from bus.values import (
    as_items,
    as_mapping,
    enum_text,
    get_field,
    is_true,
    optional_int,
    optional_text,
    parse_timestamp,
)

# NTA marks open-ended alerts with an end in the year 3000
OPEN_ENDED_ALERT_AFTER = datetime(2100, 1, 1, tzinfo=timezone.utc)


# first match wins, header is checked before description. NTA leaves cause and
# effect as UNKNOWN on every alert, so the text is all there is to go on
_BUS_ALERT_CATEGORY_RULES = (
    (
        "disruption",
        re.compile(
            r"cancel|suspend|withdrawn|not (?:be )?(?:served|serving|operat)"
            r"|unable to serve|no services?\b",
            re.I,
        ),
    ),
    ("diversion", re.compile(r"divert|diversion", re.I)),
    (
        "stop_change",
        re.compile(
            r"stop (?:closure|change|relocat|move)|temporary stop|terminus change"
            r"|change of stop",
            re.I,
        ),
    ),
    ("delay", re.compile(r"delay|reduced (?:frequency|service)|reliability", re.I)),
    ("works", re.compile(r"\bworks\b|roadworks|road closure|road closed", re.I)),
    (
        "timetable",
        re.compile(r"revised times|timetable|new .*service|pilot|frequency", re.I),
    ),
)


def classify_bus_alert(header: str, description: str) -> str:
    for text in (header, description):
        for category, pattern in _BUS_ALERT_CATEGORY_RULES:
            if pattern.search(text):
                return category
    return "other"


def _translated_text(value: object) -> str:
    """first English translation of a GTFS-RT TranslatedString, else the first"""

    translations = [
        item for item in map(as_mapping, as_items(get_field(as_mapping(value), "translation")))
        if item is not None
    ]
    for item in translations:
        if (optional_text(get_field(item, "language")) or "en").lower().startswith("en"):
            return optional_text(get_field(item, "text")) or ""
    return optional_text(get_field(translations[0], "text")) or "" if translations else ""


@dataclass(frozen=True)
class ParsedServiceAlert:
    alert_key: str
    entity_id: str | None
    header: str
    description: str
    url: str | None
    cause: str | None
    effect: str | None
    severity: str | None
    category: str
    starts_at: datetime | None
    ends_at: datetime | None
    active_periods: str
    agency_ids: list[str]
    route_ids: list[str]
    stop_ids: list[str]
    informed_entities: str
    content_hash: str


def parse_service_alerts(
    payload: Mapping[str, Any] | str | bytes | bytearray,
) -> list[ParsedServiceAlert]:
    """Normalize GTFS-Realtime Alert entities. Bad entities are skipped."""

    decoded = json.loads(payload) if isinstance(payload, (str, bytes, bytearray)) else payload
    if not isinstance(decoded, Mapping):
        raise ValueError("GTFS-Realtime response must be a JSON object")

    alerts: dict[str, ParsedServiceAlert] = {}
    for raw_entity in as_items(get_field(decoded, "entity", "entities")):
        entity = as_mapping(raw_entity)
        alert = as_mapping(get_field(entity, "alert"))
        if alert is None or is_true(get_field(entity, "isDeleted")):
            continue
        header = _translated_text(get_field(alert, "headerText"))
        if not header:
            continue
        description = _translated_text(get_field(alert, "descriptionText"))

        periods = []
        for raw_period in as_items(get_field(alert, "activePeriod")):
            period = as_mapping(raw_period)
            start = parse_timestamp(get_field(period, "start"))
            end = parse_timestamp(get_field(period, "end"))
            if end is not None and end >= OPEN_ENDED_ALERT_AFTER:
                end = None
            periods.append((start, end))
        starts = [start for start, _end in periods if start is not None]
        open_ended = not periods or any(end is None for _start, end in periods)
        ends = [end for _start, end in periods if end is not None]

        entities = []
        for raw_informed in as_items(get_field(alert, "informedEntity")):
            informed = as_mapping(raw_informed)
            if informed is None:
                continue
            trip = as_mapping(get_field(informed, "trip"))
            entities.append(
                {
                    key: value
                    for key, value in (
                        ("agency_id", optional_text(get_field(informed, "agencyId"))),
                        ("route_id", optional_text(get_field(informed, "routeId"))
                         or optional_text(get_field(trip, "routeId"))),
                        ("route_type", optional_int(get_field(informed, "routeType"))),
                        ("stop_id", optional_text(get_field(informed, "stopId"))),
                        ("trip_id", optional_text(get_field(trip, "tripId"))),
                    )
                    if value is not None
                }
            )
        entities.sort(key=lambda item: json.dumps(item, sort_keys=True))
        agency_ids = sorted({e["agency_id"] for e in entities if "agency_id" in e})
        route_ids = sorted({e["route_id"] for e in entities if "route_id" in e})
        stop_ids = sorted({e["stop_id"] for e in entities if "stop_id" in e})
        starts_at = min(starts) if starts else None
        periods_json = json.dumps(
            [[s.isoformat() if s else None, e.isoformat() if e else None] for s, e in periods]
        )
        entities_json = json.dumps(entities, sort_keys=True)
        parsed = ParsedServiceAlert(
            # NTA entity ids look like ID-<creation time> and survive edits.
            # without one, header, start and agencies are the best identity left
            alert_key=optional_text(get_field(entity, "id"))
            or stable_payload_hash(
                {"header": header, "starts_at": starts_at, "agencies": agency_ids}
            ),
            entity_id=optional_text(get_field(entity, "id")),
            header=header,
            description=description,
            url=_translated_text(get_field(alert, "url")) or None,
            cause=enum_text(get_field(alert, "cause")),
            effect=enum_text(get_field(alert, "effect")),
            severity=enum_text(get_field(alert, "severityLevel")),
            category=classify_bus_alert(header, description),
            starts_at=starts_at,
            ends_at=None if open_ended else max(ends),
            active_periods=periods_json,
            agency_ids=agency_ids,
            route_ids=route_ids,
            stop_ids=stop_ids,
            informed_entities=entities_json,
            content_hash=stable_payload_hash(
                {
                    "header": header,
                    "description": description,
                    "periods": periods_json,
                    "entities": entities_json,
                }
            ),
        )
        alerts[parsed.alert_key] = parsed
    return list(alerts.values())


async def store_service_alerts(
    pool: Any, feed_version_id: int, alerts: Sequence[ParsedServiceAlert]
) -> int:
    """Store every live alert and bump last_seen. Returns rows written."""

    if not alerts:
        return 0
    async with pool.connection() as connection:
        async with connection.transaction():
            cursor = await connection.execute(
                """WITH incoming AS (
                       SELECT * FROM jsonb_to_recordset(%s::jsonb) AS row(
                           alert_key text, entity_id text, header text,
                           description text, url text, cause text, effect text,
                           severity text, category text, starts_at timestamptz,
                           ends_at timestamptz, active_periods jsonb,
                           agency_ids text[], route_ids text[], stop_ids text[],
                           informed_entities jsonb, content_hash text)
                   )
                   INSERT INTO bus_service_alerts AS alert (
                       alert_key, feed_version_id, entity_id, header, description,
                       url, cause, effect, severity, category, starts_at, ends_at,
                       active_periods, agency_ids, route_ids, stop_ids,
                       informed_entities, content_hash
                   )
                   SELECT alert_key, %s, entity_id, header, description, url,
                          cause, effect, severity, category, starts_at, ends_at,
                          active_periods, agency_ids, route_ids, stop_ids,
                          informed_entities, content_hash
                   FROM incoming
                   ON CONFLICT (alert_key) DO UPDATE SET
                       last_seen = NOW(),
                       feed_version_id = EXCLUDED.feed_version_id,
                       entity_id = EXCLUDED.entity_id,
                       header = EXCLUDED.header,
                       starts_at = EXCLUDED.starts_at,
                       description = EXCLUDED.description,
                       url = EXCLUDED.url,
                       cause = EXCLUDED.cause,
                       effect = EXCLUDED.effect,
                       severity = EXCLUDED.severity,
                       category = EXCLUDED.category,
                       ends_at = EXCLUDED.ends_at,
                       active_periods = EXCLUDED.active_periods,
                       agency_ids = EXCLUDED.agency_ids,
                       route_ids = EXCLUDED.route_ids,
                       stop_ids = EXCLUDED.stop_ids,
                       informed_entities = EXCLUDED.informed_entities,
                       content_hash = EXCLUDED.content_hash,
                       revisions = alert.revisions
                           + (alert.content_hash <> EXCLUDED.content_hash)::int""",
                (
                    json.dumps(
                        [
                            {
                                **{
                                    field: getattr(alert, field)
                                    for field in ParsedServiceAlert.__dataclass_fields__
                                    if field not in ("active_periods", "informed_entities")
                                },
                                "starts_at": alert.starts_at.isoformat()
                                if alert.starts_at else None,
                                "ends_at": alert.ends_at.isoformat()
                                if alert.ends_at else None,
                                "active_periods": json.loads(alert.active_periods),
                                "informed_entities": json.loads(alert.informed_entities),
                            }
                            for alert in alerts
                        ]
                    ),
                    feed_version_id,
                ),
            )
            return cursor.rowcount
