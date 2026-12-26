"""TMS client: rate limit, retries, pagination, idempotent write-backs.

Endpoints and limits come from the sandbox docs. Response bodies are not
documented, so parsing is deliberately tolerant.
"""
import hashlib
import json
import random
import sqlite3
import threading
import time
import uuid
from collections import deque
from datetime import date, datetime, timedelta, timezone

import httpx

IST = timezone(timedelta(hours=5, minutes=30))
SLOTS = ("morning", "afternoon", "evening")


class TMSError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class TMSUnknownOutcome(TMSError):
    """A write may or may not have landed. Never tell the customer it did."""


def valid_reattempt_dates(today=None):
    """Today to 3 days ahead in IST, never a Sunday."""
    today = today or datetime.now(IST).date()
    days = (today + timedelta(n) for n in range(4))
    return [d for d in days if d.weekday() != 6]


class RateLimiter:
    """Sliding window. Share one instance per API key, per process."""

    def __init__(self, limit=30, window=60.0, clock=time.monotonic, sleep=time.sleep):
        self.limit, self.window, self.clock, self.sleep = limit, window, clock, sleep
        self.calls = deque()
        self.lock = threading.Lock()

    def acquire(self):
        while True:
            with self.lock:
                now = self.clock()
                while self.calls and now - self.calls[0] >= self.window:
                    self.calls.popleft()
                if len(self.calls) < self.limit:
                    self.calls.append(now)
                    return
                wait = self.window - (now - self.calls[0])
            self.sleep(wait)


class Ledger:
    """Durable record of write intents, so retries and restarts reuse one key."""

    def __init__(self, path=":memory:"):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.RLock()
        self.db.execute(
            "create table if not exists writes(seq integer primary key autoincrement,"
            " tenant text, awb text, action text, body text, key text, done int, result text)")
        self.db.commit()

    def intent(self, tenant, awb, action, body):
        """Return (key, saved_result). Only the LATEST intent is reused, so
        slot A -> B -> A sends a fresh write for the second A."""
        encoded = json.dumps(body, sort_keys=True)
        with self.lock:
            row = self.db.execute(
                "select body,key,done,result from writes where tenant=? and awb=?"
                " and action=? order by seq desc limit 1", (tenant, awb, action)).fetchone()
            if row and row[0] == encoded:
                return row[1], json.loads(row[3]) if row[2] else None
            key = str(uuid.uuid4())
            self.db.execute(
                "insert into writes(tenant,awb,action,body,key,done) values(?,?,?,?,?,0)",
                (tenant, awb, action, encoded, key))
            self.db.commit()
            return key, None

    def done(self, key, result):
        with self.lock:
            self.db.execute("update writes set done=1,result=? where key=?",
                            (json.dumps(result), key))
            self.db.commit()


class TMSClient:
    def __init__(self, base_url, api_key, ledger=None, limiter=None,
                 transport=None, attempts=6, sleep=time.sleep, today=None):
        self.today = today or (lambda: datetime.now(IST).date())
        self.http = httpx.Client(base_url=base_url, timeout=10, transport=transport,
                                 headers={"Authorization": f"Bearer {api_key}"})
        self.tenant = hashlib.sha256(api_key.encode()).hexdigest()[:16]
        self.ledger = ledger or Ledger()
        self.limiter = limiter or RateLimiter(sleep=sleep)
        self.attempts, self.sleep = attempts, sleep
        self.write_lock = threading.Lock()

    def _request(self, method, path, **kw):
        maybe_applied = False
        last = None
        for attempt in range(self.attempts):
            self.limiter.acquire()
            delay = min(8.0, 0.5 * 2 ** attempt) * random.uniform(0.5, 1.0)
            try:
                r = self.http.request(method, path, **kw)
            except httpx.TransportError as e:
                maybe_applied, last = True, TMSError(f"network: {type(e).__name__}")
            else:
                if r.status_code == 429:
                    last = TMSError("rate limited", 429)
                    delay = _retry_after(r, delay)
                elif r.status_code >= 500:
                    maybe_applied, last = True, TMSError("server error", r.status_code)
                elif r.status_code >= 400:
                    # A rejection after a lost response does not prove the first try failed.
                    kind = TMSUnknownOutcome if maybe_applied and method == "POST" else TMSError
                    raise kind(f"rejected: {r.status_code}", r.status_code)
                else:
                    try:
                        return r.json()
                    except ValueError:
                        maybe_applied, last = True, TMSError("bad response body", r.status_code)
            if attempt < self.attempts - 1:
                self.sleep(delay)
        if method == "POST" and maybe_applied:
            raise TMSUnknownOutcome(str(last), last.status)
        raise last

    def _write(self, awb, action, body):
        with self.write_lock:
            key, saved = self.ledger.intent(self.tenant, awb, action, body)
            if saved is not None:
                return saved
            result = self._request("POST", f"/v1/shipments/{awb}/{action}",
                                   json=body, headers={"Idempotency-Key": key})
            self.ledger.done(key, result)
            return result

    # reads
    def shipment(self, awb):
        return self._request("GET", f"/v1/shipments/{awb}")

    def pincode(self, code):
        return self._request("GET", f"/v1/pincodes/{code}")

    def ndr(self, status="open", awb=None, per_page=50):
        page = 1
        while page is not None:
            params = {"status": status, "page": page, "per_page": per_page}
            if awb:
                params["awb"] = awb
            body = self._request("GET", "/v1/ndr", params=params)
            yield from _items(body)
            page = body.get("next_page") if isinstance(body, dict) else None

    # writes
    def reattempt(self, awb, day: date, slot, note=""):
        if slot not in SLOTS or day not in valid_reattempt_dates(self.today()):
            raise ValueError("date or slot not allowed")
        return self._write(awb, "reattempt",
                           {"date": day.isoformat(), "slot": slot, "note": note})

    def update_address(self, awb, line1, landmark, city, pincode):
        return self._write(awb, "address", {"line1": line1, "landmark": landmark,
                                            "city": city, "pincode": pincode})

    def switch_to_prepaid(self, awb):
        return self._write(awb, "payment-mode", {"mode": "prepaid"})

    def confirm_rto(self, awb, reason):
        return self._write(awb, "rto", {"reason": reason})

    def opt_out(self, awb):
        return self._write(awb, "opt-out", {})


def _items(body):
    """The list key is undocumented: accept a bare list or any usual key."""
    if isinstance(body, list):
        return body
    for key in ("data", "items", "events", "results", "ndr", "ndrs"):
        if isinstance(body.get(key), list):
            return body[key]
    raise TMSError("unrecognised list response")


def _retry_after(response, default):
    try:
        return max(0.0, float(response.headers["Retry-After"]))
    except (KeyError, ValueError):
        return default
