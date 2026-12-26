from datetime import datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from dellivery.agent import Agent
from dellivery.app import create_app
from dellivery.fake import DEMO, FakeTMS
from dellivery.llm import mask
from dellivery.nlu import read
from dellivery.store import Store
from dellivery.tms import IST, RateLimiter, TMSClient

SATURDAY = datetime(2026, 12, 26, 13, 0, tzinfo=IST)


def setup(lose=0, attempts=6):
    fake, store = FakeTMS(DEMO, lose=lose), Store()
    tms = TMSClient("http://t", "k", transport=httpx.MockTransport(fake), today=SATURDAY.date,
                    limiter=RateLimiter(10**6), sleep=lambda s: None, attempts=attempts)
    return fake, store, Agent(store, lambda t: tms, now=lambda: SATURDAY)


def test_nothing_written_before_confirmation_and_repeat_yes_is_noop():
    fake, _, agent = setup(lose=2)
    conv, _ = agent.start(DEMO[0], "t")
    agent.handle(conv["id"], "Monday evening")
    assert fake.writes == []
    agent.handle(conv["id"], "yes")
    agent.handle(conv["id"], "yes")
    assert [w[2]["date"] for w in fake.writes] == ["2026-12-28"]


def test_sunday_is_offered_as_monday():
    fake, _, agent = setup()
    conv, _ = agent.start(DEMO[0], "t")
    assert "Mon 28 Dec" in agent.handle(conv["id"], "tomorrow evening please")[0]
    assert fake.writes == []


def test_unknown_outcome_never_claims_success():
    fake, store, agent = setup(lose=99, attempts=2)
    conv, _ = agent.start(DEMO[0], "t")
    agent.handle(conv["id"], "Monday evening")
    reply = agent.handle(conv["id"], "yes")[0]
    assert "confirm nahi ho paya" in reply and store.get(conv["id"])["status"] == "needs_human"
    assert len(fake.writes) == 1


def test_bad_and_unserviceable_pincode_are_not_written():
    fake, _, agent = setup()
    conv, _ = agent.start(DEMO[1], "t")
    agent.handle(conv["id"], "House 4, MG Road, near SBI ATM, pincode 56003")
    agent.handle(conv["id"], "999999")
    assert fake.writes == []
    agent.handle(conv["id"], "560038")
    agent.handle(conv["id"], "yes")
    assert fake.writes[0][2]["pincode"] == "560038"


def test_opt_out_blocks_future_contact():
    fake, store, agent = setup()
    conv, _ = agent.start(DEMO[0], "t")
    assert len(agent.handle(conv["id"], "STOP")) == 1
    assert agent.handle(conv["id"], "hello") == []
    again = {**DEMO[0], "awb": "OTHER"}
    assert agent.start(again, "t")[1] == []


def test_mask_removes_phone_and_name():
    assert mask("Asha here, call 98765 43210", ["Asha"]) == "[name] here, call [number]"


@pytest.fixture
def web(monkeypatch):
    for key, value in {"EVAL_HOOKS": "1", "OPS_PASSWORD": "pw", "TMS_API_KEY": "k"}.items():
        monkeypatch.setenv(key, value)
    return TestClient(create_app(Store(), httpx.MockTransport(FakeTMS(DEMO))))


def test_eval_hooks_and_console(web):
    started = web.post("/api/eval/conversations", json={"awb": "DEMO0", "tms_api_key": "k"}).json()
    assert len(started["messages"]) == 1
    url = f"/api/eval/conversations/{started['conversation_id']}/messages"
    assert web.post(url, json={"text": "STOP"}).json()["messages"]
    assert web.get("/api/ops/metrics").status_code == 401
    assert web.get("/api/ops/metrics", auth=("ops", "pw")).json()["contacted"] == 1
    path = f"/api/ops/conversations/{started['conversation_id']}/takeover"
    assert web.post(path, json={"text": ""}, auth=("ops", "pw")).status_code == 409


@pytest.mark.parametrize("text,intent", [
    ("I don't want to pay online", "unknown"), ("online nahi karna, cash dunga kal subah", "reattempt"),
    ("order cancel mat karna, kal bhejo", "reattempt"), ("please stop calling and messaging me", "opt_out"),
    ("You people are useless idiots, stop wasting my time", "abuse")])
def test_risky_phrasings(text, intent):
    assert read(text, SATURDAY.date())[0] == intent


def test_delivery_time_is_not_written_into_address():
    fake, _, agent = setup()
    conv, _ = agent.start(DEMO[1], "t")
    agent.handle(conv["id"], "House 4, MG Road, near SBI ATM, pincode 560038, Monday evening")
    agent.handle(conv["id"], "yes")
    assert fake.writes[0][2]["line1"] == "House 4, MG Road"
    assert [w[1] for w in fake.writes] == ["address", "reattempt"]
