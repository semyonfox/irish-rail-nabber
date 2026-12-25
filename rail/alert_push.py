"""Send one notice to a phone or browser. `send` is the only way in."""

import asyncio
import base64
import json
import logging
import os
import re
import time
from email.utils import parsedate_to_datetime
from typing import NamedTuple
from urllib.parse import quote, urlencode, urlsplit

import aiohttp

from rail.timetable import DUBLIN

logger = logging.getLogger(__name__)

FCM = "https://fcm.googleapis.com/v1/projects/"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
MAX_RESPONSE = 128 * 1024
TIMEOUT = aiohttp.ClientTimeout(total=10, ceil_threshold=10)
RETRY = "retry"
REFUSED = "refused"
FAILED = "failed"
SENT = "sent"
# the provider wants less traffic, so everything waits and not just this notice
LIMITED = "limited"


class Outcome(NamedTuple):
    status: str
    wait: int = 0


class Reply(NamedTuple):
    # 0 means the provider never gave a full answer
    code: int = 0
    wait: int = 0
    body: bytes = b""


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


def retry_after(value):
    try:
        seconds = int(value) if value.isdigit() else parsedate_to_datetime(value).timestamp() - time.time()
    except ValueError:
        return 0
    return min(max(int(seconds), 0), 3600)


async def post(session, url, headers, body):
    try:
        async with session.post(url, headers=headers, data=body, timeout=TIMEOUT,
                                allow_redirects=False, auto_decompress=False) as response:
            output = bytearray()
            async for data in response.content.iter_chunked(8192):
                if len(output) + len(data) > MAX_RESPONSE:
                    output.clear()
                    break
                output.extend(data)
            return Reply(response.status, retry_after(response.headers.get("Retry-After", "")), bytes(output))
    except (aiohttp.ClientError, TimeoutError):
        return Reply()


def outcome(reply, gone):
    if 200 <= reply.code < 300:
        return Outcome(SENT)
    if gone:
        return Outcome(REFUSED)
    if reply.code == 429:
        return Outcome(RETRY, reply.wait or 60)
    if reply.code == 0 or reply.code >= 500:
        return Outcome(RETRY, reply.wait or 10)
    return Outcome(FAILED)


async def browser(session, row):
    if not allowed_web(row["endpoint"]):
        return Outcome(FAILED)
    try:
        headers, body = encrypted(row)
    except Exception:
        return Outcome(FAILED)
    reply = await post(session, row["endpoint"], headers, body)
    return outcome(reply, reply.code in (404, 410))


class Access(NamedTuple):
    project: str
    token: str
    expires: float


access = None
access_lock = asyncio.Lock()


def assertion(account, now):
    from cryptography.hazmat.primitives.asymmetric.padding import PKCS1v15
    from cryptography.hazmat.primitives.hashes import SHA256
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    def part(value):
        return base64.urlsafe_b64encode(value).rstrip(b"=")

    claims = {"iss": account["client_email"], "scope": FCM_SCOPE, "aud": GOOGLE_TOKEN,
              "iat": now, "exp": now + 3600}
    unsigned = b".".join(part(json.dumps(v).encode()) for v in ({"alg": "RS256", "typ": "JWT"}, claims))
    key = load_pem_private_key(account["private_key"].encode(), None)
    return (unsigned + b"." + part(key.sign(unsigned, PKCS1v15(), SHA256()))).decode()


async def authorise(session):
    """A Google access token for about an hour, or why there isn't one."""
    global access
    async with access_lock:
        now = int(time.time())
        if access and now < access.expires:
            return access
        try:
            with open(os.environ["FCM_KEY_FILE"], encoding="utf-8") as file:
                account = json.load(file)
            form = {"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                    "assertion": assertion(account, now)}
            project = account["project_id"]
        except Exception as error:
            # the message could quote the key, so only its type is logged
            logger.error("phone alerts can't be sent, the Firebase key file is missing or unreadable (%s)",
                         type(error).__name__)
            return Outcome(FAILED)
        reply = await post(session, GOOGLE_TOKEN, {"Content-Type": "application/x-www-form-urlencoded"},
                           urlencode(form).encode())
        result = outcome(reply, False)
        if result.status == SENT:
            try:
                answer = json.loads(reply.body)
                access = Access(project, answer["access_token"], now + int(answer["expires_in"]) - 300)
                return access
            except (ValueError, KeyError, TypeError):
                result = Outcome(FAILED)
        logger.error("phone alerts can't be sent, Google answered %s to the Firebase key", reply.code)
        return result


def fcm_error(body):
    try:
        for detail in json.loads(body)["error"]["details"]:
            code = detail.get("errorCode")
            if isinstance(code, str) and re.fullmatch(r"[A-Z_]{1,40}", code):
                return code
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        pass
    return "unknown"


async def android(session, row):
    global access
    auth = await authorise(session)
    if isinstance(auth, Outcome):
        return auth
    notice = message(row)
    # a newer notice about the same train or bus replaces the older one on the phone
    tag = f"{row['mode']}:{row['service_date']}:{row['train_code']}"
    payload = {"message": {
        "token": row["endpoint"],
        "notification": {"title": notice["title"], "body": notice["body"]},
        # expo-notifications reads `body` as json, and firebase reserves the key `from`
        "data": {"body": json.dumps(notice["data"]), "tag": tag},
        "android": {"priority": "HIGH", "ttl": "600s",
                    "notification": {"channel_id": "trip-alerts", "tag": tag}},
    }}
    reply = await post(session, f"{FCM}{quote(auth.project, safe='')}/messages:send",
                       {"Authorization": "Bearer " + auth.token, "Content-Type": "application/json"},
                       json.dumps(payload).encode())
    code = fcm_error(reply.body) if reply.code >= 400 else ""
    # a wrong project is a 404 too, and must not delete anyone's phone
    result = outcome(reply, reply.code == 404 and code == "UNREGISTERED")
    if reply.code == 401:
        access = None
        result = Outcome(RETRY, 10)
    elif reply.code == 429:
        result = Outcome(LIMITED, result.wait)
    if result.status not in (SENT, REFUSED):
        logger.warning("Firebase did not take a notice, status %s, %s", reply.code, code or "no answer")
    return result


async def send(session, row):
    return await (android if row["kind"] == "android" else browser)(session, row)
