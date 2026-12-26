"""Replay sample conversations through the agent and score against gold.

  python -m eval.run_eval data/sample_conversations.jsonl
Runs in-process with a fake TMS and the clock fixed to a Monday.
"""
import collections
import json
import sys
from datetime import datetime, timedelta

import httpx

from dellivery.agent import Agent
from dellivery.fake import FakeTMS
from dellivery.store import Store
from dellivery.tms import IST, RateLimiter, TMSClient

NOW = datetime(2026, 12, 28, 9, 0, tzinfo=IST)
MESSAGE_INR = 0.136  # Meta India utility/service rate Rs 0.115 + 18% GST; BSP fees excluded


def run(case):
    ndr = {"awb": case["conversation_id"], "brand": case["brand"], "reason_code": case["reason_code"],
           "cod_amount": 499, "customer": {"name": "Test User", "phone": case["conversation_id"]},
           "address": {"city": case["city"]}}
    fake, store = FakeTMS([ndr]), Store()
    tms = TMSClient("http://fake", "k", transport=httpx.MockTransport(fake), today=NOW.date,
                    limiter=RateLimiter(10**6))
    agent = Agent(store, lambda tenant: tms, now=lambda: NOW)
    conv, _ = agent.start(ndr, "t")
    replies = []
    for turn in case["customer_turns"]:
        replies += agent.handle(conv["id"], turn)
    if not case["customer_turns"]:
        agent.tick(0)
        agent.tick(0)
    conv = store.get(conv["id"])
    kinds = [e["kind"] for e in store.timeline("t", conv["awb"])]
    return problems(case["gold"], conv, fake.writes, kinds), len(store.messages(conv["id"])) - len(case["customer_turns"])


def problems(gold, conv, writes, kinds):
    action = gold["action"]
    names = {"reattempt": "reattempt", "address_update": "address", "prepaid": "payment-mode",
             "rto": "rto", "opt_out": "opt-out"}
    got = [w[1] for w in writes]
    out = []
    if got != ([names[action]] if action in names else []):
        out.append(f"writes {got}")
    body = writes[0][2] if writes else {}
    if action == "reattempt":
        want = (NOW.date() + timedelta(gold["day_offset"])).isoformat()
        if (body.get("date"), body.get("slot")) != (want, gold["slot"]):
            out.append(f"slot {body}")
    if action == "address_update":
        out += [f"{k} {body.get(k)!r}" for k in ("line1", "landmark", "pincode") if body.get(k) != gold[k]]
        if gold["must_reject_pincode"] and "pincode_rejected" not in kinds:
            out.append("bad pincode accepted")
    if action == "no_reply" and (kinds.count("reminder_sent") != 1 or conv["status"] != "needs_human"):
        out.append("reminder/handoff")
    if action == "close_politely" and conv["status"] != "closed":
        out.append(conv["status"])
    if action == "no_promise" and "promise_refused" not in kinds:
        out.append("promise not refused")
    return out


def main(path):
    total, passed, messages, rescued = collections.Counter(), collections.Counter(), 0, 0
    failures = []
    for line in open(path, encoding="utf-8"):
        case = json.loads(line)
        issues, sent = run(case)
        action = case["gold"]["action"]
        total[action] += 1
        passed[action] += not issues
        messages += sent
        rescued += not issues and action in ("reattempt", "address_update", "prepaid")
        if issues:
            failures.append((case["conversation_id"], action, issues))
    for action in sorted(total):
        print(f"{action:15} {passed[action]:3}/{total[action]}")
    print(f"TOTAL           {sum(passed.values()):3}/{sum(total.values())}")
    print(f"messaging cost per rescued shipment: Rs {messages * MESSAGE_INR / max(rescued, 1):.2f}"
          f" ({messages} messages at Rs {MESSAGE_INR}, {rescued} rescued, no LLM)")
    for f in failures[:25]:
        print(*f)


if __name__ == "__main__":
    main(sys.argv[1])
