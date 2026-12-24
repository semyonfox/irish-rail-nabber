"""One bounded request to an Expo or browser push service."""

import base64
import json
import os
import re
import time
from urllib.parse import urlsplit
from uuid import UUID

import aiohttp

from rail.timetable import DUBLIN

EXPO = "https://exp.host/--/api/v2/push/"
MAX_RESPONSE = 128 * 1024
TIMEOUT = aiohttp.ClientTimeout(total=5, ceil_threshold=10)
RETRY = "retry"
REFUSED = "refused"
FAILED = "failed"
SENT = "sent"


def allowed_web(endpoint):
    if (len(endpoint) > 2048 or not endpoint.isascii() or "\\" in endpoint or "#" in endpoint
            or any(ord(c) < 33 or ord(c) == 127 for c in endpoint)):
        return False
    try:
        url = urlsplit(endpoint)
    except ValueError:
        return False
    host = url.netloc
    return (url.scheme == "https" and url.geturl() == endpoint and bool(url.path.strip("/"))
            and (host in ("fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com")
                 or bool(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.notify\.windows\.com", host))))


def message(row):
    e = row["evidence"]
    clock = row["scheduled_departure"].astimezone(DUBLIN).strftime("%H:%M")
    label = e["label"][:100]
    rail = row["mode"] == "rail"
    subject = f"{clock} to {label}" if rail else f"Bus {label} at {clock}"
    if row["cancelled"]:
        body = f"{subject} is cancelled."
    else:
        body = f"{subject} is {row['delay_minutes']} minutes late."
        if rail:
            body += f" Now expected {row['expected_departure'].astimezone(DUBLIN):%H:%M}."
    return {"title": "Traein", "body": body, "data": {
        "alertId": str(row["alert_id"]), "mode": row["mode"], "from": e["from"], "to": e["to"],
    }}


def encrypted(row):
    from py_vapid import Vapid
    from pywebpush import WebPusher

    if not os.getenv("VAPID_PUBLIC_KEY", "").strip():
        raise ValueError("web push disabled")
    endpoint = row["endpoint"]
    subscription = {"endpoint": endpoint, "keys": {
        "auth": base64.urlsafe_b64encode(row["auth_secret"]),
        "p256dh": base64.urlsafe_b64encode(row["p256dh"]),
    }}
    payload = WebPusher(subscription).encode(json.dumps(message(row)).encode())["body"]
    signer = Vapid.from_string(os.environ["VAPID_PRIVATE_KEY"])
    headers = signer.sign({"sub": os.environ["VAPID_SUBJECT"],
                           "aud": "https://" + urlsplit(endpoint).netloc,
                           "exp": int(time.time()) + 3600})
    headers.update({"TTL": "600", "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream"})
    return headers, payload


async def post(session, url, headers, body):
    try:
        async with session.post(url, headers=headers, data=body, timeout=TIMEOUT,
                                allow_redirects=False, auto_decompress=False) as response:
            if 500 <= response.status < 600:
                return RETRY, None
            if response.status in (404, 410):
                return REFUSED, None
            if not 200 <= response.status < 300 or response.headers.get("Content-Encoding", "identity") != "identity":
                return FAILED, None
            output = bytearray()
            async for data in response.content.iter_chunked(8192):
                if len(output) + len(data) > MAX_RESPONSE:
                    return FAILED, None
                output.extend(data)
            return SENT, output
    except (aiohttp.ClientConnectionError, TimeoutError):
        return RETRY, None
    except (aiohttp.ClientError, ValueError):
        return FAILED, None


async def browser(session, row):
    if not allowed_web(row["endpoint"]):
        return FAILED
    try:
        headers, body = encrypted(row)
    except Exception:
        return FAILED
    status, _ = await post(session, row["endpoint"], headers, body)
    return status


def result(ticket, receipt):
    if not isinstance(ticket, dict):
        return FAILED, None
    if ticket.get("status") == "error":
        details = ticket.get("details")
        if isinstance(details, dict) and details.get("error") == "DeviceNotRegistered":
            return REFUSED, None
    if ticket.get("status") == "ok":
        if receipt:
            return SENT, None
        value = ticket.get("id")
        if isinstance(value, str) and len(value) == 36:
            try:
                if str(UUID(value)) == value:
                    return SENT, value
            except ValueError:
                pass
    return FAILED, None


async def expo(session, rows, receipts=False):
    failed = [(FAILED, None)] * len(rows)
    if not 1 <= len(rows) <= 100:
        return failed
    headers = {"Content-Type": "application/json", "Accept-Encoding": "identity"}
    if token := os.getenv("EXPO_ACCESS_TOKEN"):
        headers["Authorization"] = "Bearer " + token
    if receipts:
        payload = {"ids": [r["receipt_id"] for r in rows]}
    else:
        if not all(re.fullmatch(r"ExponentPushToken\[[A-Za-z0-9_-]{20,64}\]", r["endpoint"]) for r in rows):
            return failed
        payload = [dict(message(r), to=r["endpoint"], ttl=600, channelId="trip-alerts") for r in rows]
    url = EXPO + ("getReceipts" if receipts else "send")
    status, body = await post(session, url, headers, json.dumps(payload).encode())
    if status == RETRY:
        return [(RETRY, None)] * len(rows)
    if status != SENT:
        return failed
    try:
        envelope = json.loads(body)
    except (ValueError, RecursionError):
        return failed
    if not isinstance(envelope, dict) or envelope.get("errors"):
        return failed
    data = envelope.get("data")
    if receipts and isinstance(data, dict):
        return [result(data.get(row["receipt_id"]), True) for row in rows]
    if not receipts and isinstance(data, list) and len(data) == len(rows):
        return [result(ticket, False) for ticket in data]
    return failed
