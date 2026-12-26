import json
from datetime import date

import httpx
import pytest

from dellivery.tms import (TMSClient, TMSUnknownOutcome, RateLimiter,
                           valid_reattempt_dates)


class FakeTMS:
    """Applies each Idempotency-Key once; can lose the response after applying."""

    def __init__(self, lose=0):
        self.lose, self.seen, self.applied = lose, {}, []

    def __call__(self, req):
        key = req.headers["Idempotency-Key"]
        if key not in self.seen:
            self.applied.append(json.loads(req.content))
            self.seen[key] = {"ok": True}
        if self.lose:
            self.lose -= 1
            raise httpx.ReadTimeout("lost", request=req)
        return httpx.Response(200, json=self.seen[key])


def client(handler, **kw):
    return TMSClient("http://tms", "k", transport=httpx.MockTransport(handler),
                     sleep=lambda s: None, **kw)


def test_lost_response_applies_once():
    fake = FakeTMS(lose=2)
    client(fake).confirm_rto("A1", "refused")
    assert len(fake.applied) == 1


def test_repeat_is_noop_but_change_back_is_sent():
    fake = FakeTMS()
    c = client(fake)
    day = valid_reattempt_dates()[-1]
    for slot in ("morning", "morning", "evening", "morning"):
        c.reattempt("A1", day, slot)
    assert [b["slot"] for b in fake.applied] == ["morning", "evening", "morning"]


def test_unknown_outcome_then_retry_reuses_key():
    fake = FakeTMS(lose=2)
    c = client(fake, attempts=2)
    with pytest.raises(TMSUnknownOutcome):
        c.confirm_rto("A1", "refused")
    c.confirm_rto("A1", "refused")
    assert len(fake.applied) == 1


def test_pagination():
    def handler(req):
        page = int(req.url.params["page"])
        return httpx.Response(200, json={"data": [page], "next_page": page + 1 if page < 3 else None})
    assert list(client(handler).ndr()) == [1, 2, 3]


def test_rate_limiter_waits_for_window():
    now, slept = [0.0], []
    def sleep(s):
        slept.append(s)
        now[0] += s
    limiter = RateLimiter(2, 60, clock=lambda: now[0], sleep=sleep)
    for _ in range(3):
        limiter.acquire()
    assert slept == [60]


def test_no_sunday_and_three_days():
    assert valid_reattempt_dates(date(2026, 12, 26)) == [
        date(2026, 12, 26), date(2026, 12, 28), date(2026, 12, 29)]
