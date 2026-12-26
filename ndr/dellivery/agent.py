"""Orchestrator: one conversation per shipment. Code decides every action."""
import hashlib
import json
import logging
import os
import threading
import time
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

from . import llm, nlu
from .messages import say
from .tms import IST, TMSError, TMSUnknownOutcome, valid_reattempt_dates

log = logging.getLogger("agent")
BRANDS = json.loads((Path(__file__).parent / "brands.json").read_text())
SLOT_END = {"morning": 12, "afternoon": 16, "evening": 20}  # assumed hours, confirm with ops
NORTH = {"Delhi", "Lucknow", "Patna", "Jaipur", "Kanpur", "Noida", "Gurugram", "Indore", "Bhopal", "Varanasi"}
TAMIL = {"Chennai", "Coimbatore", "Madurai", "Salem", "Tiruchirappalli"}


def opening_language(ndr):
    preferred = (ndr.get("customer") or {}).get("preferred_language")
    codes = {"hindi": "hi", "tamil": "ta", "english": "en", "hinglish": "hinglish", "hi": "hi", "ta": "ta", "en": "en"}
    if preferred and preferred.lower() in codes:
        return codes[preferred.lower()]
    city = (ndr.get("address") or {}).get("city")
    return "ta" if city in TAMIL else "hinglish" if city in NORTH else "en"


class Agent:
    def __init__(self, store, client_for, now=None):
        self.store = store
        self.client_for = client_for  # tenant -> TMSClient
        self.now = now or (lambda: datetime.now(IST))
        self.locks = defaultdict(threading.Lock)

    def brand(self, conv):
        return {**BRANDS["default"], **BRANDS.get(conv["brand"], {})}

    def _say(self, conv, key, **values):
        values.setdefault("brand", conv["brand"])
        values.setdefault("support", self.brand(conv)["support"])
        lang = conv["language"] if conv["language"] in self.brand(conv)["languages"] else "en"
        if values.get("slot"):
            values["slot"] = say(lang, values["slot"])
        return say(lang, key, **values)

    def _send(self, conv, replies, who="agent"):
        for text in replies:
            self.store.add_message(conv["id"], who, text)
        return replies

    # ---------- start ----------
    def start(self, ndr, tenant):
        """Return (conversation, new_messages). Safe to call twice for one NDR."""
        awb = ndr["awb"]
        with self.locks[(tenant, awb)]:
            conv = self.store.find(tenant, awb)
            customer = ndr.get("customer") or {}
            if conv:
                return conv, []
            phone_hash = hashlib.sha256(str(customer.get("phone", awb)).encode()).hexdigest()
            conv = self.store.create(tenant, awb, {
                "brand": ndr.get("brand", "your"), "reason": ndr["reason_code"],
                "name": (customer.get("name") or "").split(" ")[0], "phone_hash": phone_hash,
                "phone_masked": "******" + str(customer.get("phone", ""))[-4:],
                "city": (ndr.get("address") or {}).get("city", ""), "amount": ndr.get("cod_amount", ""),
                "language": opening_language(ndr), "status": "awaiting_customer", "outcome": None,
                "pending": None, "draft": {}, "asked": [], "misses": 0, "reminded": False,
                "attempted_at": ndr.get("attempted_at"), "resolved_at": None, "llm_tokens": 0})
            self.store.event(conv, "ndr_received", ndr["reason_code"])
            if self.store.is_opted_out(tenant, phone_hash):
                conv["status"] = "opted_out"
                self.store.save(conv)
                self.store.event(conv, "not_contacted", "customer opted out earlier")
                return conv, []
            reason = conv["reason"] if conv["reason"] in (
                "ADDRESS_ISSUE", "CUSTOMER_REFUSED", "COD_NOT_READY", "FUTURE_DELIVERY_REQUESTED"
            ) else "CUSTOMER_NOT_REACHABLE"
            text = self._say(conv, f"open_{reason}", name=conv["name"], amount=conv["amount"])
            text += " " + self._say(conv, "stop_hint")
            self.store.event(conv, "contacted", conv["language"])
            return conv, self._send(conv, [text])

    # ---------- customer turn ----------
    def handle(self, cid, text):
        conv = self.store.get(cid)
        with self.locks[(conv["tenant"], conv["awb"])]:
            conv = self.store.get(cid)
            self.store.add_message(cid, "customer", text)
            if conv["status"] == "opted_out":
                return []
            conv["language"] = nlu.detect_language(text, conv["language"])
            today = self.now().date()
            expecting = conv["reason"] == "ADDRESS_ISSUE" or bool(conv["draft"])
            intent, data = nlu.read(text, today, expecting)
            if intent == "unknown":
                guess = llm.classify(text, today, [conv["name"]],
                                     lambda n: conv.update(llm_tokens=conv["llm_tokens"] + n))
                if guess:
                    intent, data = guess
            self.store.event(conv, "customer_message", intent)
            if conv["status"] == "human" and intent != "opt_out":
                self.store.save(conv)
                return []
            replies = self._act(conv, intent, data)
            self.store.save(conv)
            return self._send(conv, replies)

    def _act(self, conv, intent, data):
        pending = conv["pending"]
        if intent == "opt_out":
            return self._opt_out(conv)
        if intent == "abuse":
            conv.update(status="closed", pending=None)
            self.store.event(conv, "closed", "abusive message, no write-back")
            return [self._say(conv, "abuse")]
        if intent == "promise":
            self.store.event(conv, "promise_refused")
            return [self._say(conv, "no_promise")]
        if intent == "yes":
            if pending:
                return self._execute(conv)
            if conv["outcome"]:
                return [self._say(conv, "done_" + conv["outcome"], **conv.get("done_values", {}))]
            return [self._say(conv, "ask_address" if conv["reason"] == "ADDRESS_ISSUE" else "ask_day")]
        if intent == "no":
            conv.update(pending=None, draft={}, status="awaiting_customer")
            return [self._say(conv, "ask_when")]
        if intent in ("off_topic", "unknown"):
            conv["misses"] += 1
            if conv["misses"] >= 3:
                return self._handoff(conv, "not understood three times")
            return [self._say(conv, "redirect")]
        conv["misses"] = 0
        action = intent
        if action not in self.brand(conv)["actions"]:
            return [self._say(conv, "not_allowed")]
        if action == "address":
            return self._address(conv, data)
        if action == "reattempt":
            return self._reattempt(conv, data)
        return self._propose(conv, {"action": action})

    def _propose(self, conv, pending, key=None, **values):
        conv.update(pending=pending, status="confirming")
        return [self._say(conv, key or "confirm_" + pending["action"], **values)]

    def _slots(self):
        now = self.now()
        return [(d, s) for d in valid_reattempt_dates(now.date()) for s in SLOT_END
                if d > now.date() or now.hour < SLOT_END[s]]

    def _reattempt(self, conv, data):
        draft = conv["draft"]
        if data.get("day"):
            draft["day"] = data["day"].isoformat()
        if data.get("slot"):
            draft["slot"] = data["slot"]
        conv.update(pending=None, status="awaiting_customer")
        if "day" not in draft:
            return [self._say(conv, "ask_day")]
        if "slot" not in draft:
            return [self._say(conv, "ask_slot", day=_day(draft["day"]))]
        wanted = (date.fromisoformat(draft["day"]), draft["slot"])
        slots = self._slots()
        if wanted in slots:
            return self._propose(conv, {"action": "reattempt", "day": draft["day"], "slot": draft["slot"]},
                                 day=_day(draft["day"]), slot=draft["slot"])
        same_time = [x for x in slots if x[1] == wanted[1] and x[0] > wanted[0]]
        day, slot = (same_time or slots)[0]
        return self._propose(conv, {"action": "reattempt", "day": day.isoformat(), "slot": slot},
                             "date_unavailable", day=_day(day.isoformat()), slot=slot)

    def _address(self, conv, data):
        draft = conv["draft"]
        conv.update(pending=None, status="awaiting_customer")
        for key in ("line1", "landmark", "pincode"):
            if data.get(key):
                draft[key] = data[key]
        for key in ("day", "slot"):
            if data.get(key):
                draft[key] = data[key].isoformat() if key == "day" else data[key]
        if data.get("bad_pincode") and not data.get("pincode"):
            draft.pop("pincode", None)
            self.store.event(conv, "pincode_rejected", "not 6 digits")
            return [self._say(conv, "bad_pincode", pincode=data["bad_pincode"])]
        if "line1" not in draft and "pincode" not in draft:
            return [self._say(conv, "ask_address")]
        for key in ("line1", "pincode", "landmark"):
            # A landmark is asked for once; house/street and pincode are required.
            if key not in draft and not (key == "landmark" and key in conv["asked"]):
                conv["asked"].append(key)
                return [self._say(conv, "ask_" + key)]
        if data.get("pincode") or not draft.get("checked"):
            if not self._serviceable(conv, draft["pincode"]):
                bad = draft.pop("pincode")
                self.store.event(conv, "pincode_rejected", "not serviceable")
                return [self._say(conv, "unserviceable", pincode=bad)]
            draft["checked"] = True
        pending = {"action": "address", "line1": draft["line1"], "landmark": draft.get("landmark", ""),
                   "pincode": draft["pincode"]}
        if draft.get("day") and draft.get("slot"):
            if (date.fromisoformat(draft["day"]), draft["slot"]) in self._slots():
                pending.update(day=draft["day"], slot=draft["slot"])
        shown = ", ".join(x for x in (pending["line1"], pending["landmark"], pending["pincode"]) if x)
        if "day" in pending:
            shown += f" ({_day(pending['day'])}, {say(conv['language'], pending['slot'])})"
        return self._propose(conv, pending, address=shown)

    def _serviceable(self, conv, pincode):
        try:
            body = self.client_for(conv["tenant"]).pincode(pincode)
        except TMSError as e:
            # 4xx means rejected. On an outage, continue: the TMS also checks on write.
            return not (e.status and 400 <= e.status < 500 and e.status != 429)
        flags = [body.get(k) for k in ("serviceable", "is_serviceable", "deliverable") if k in body]
        return bool(flags[0]) if flags else True

    def _execute(self, conv):
        p, tms, awb = conv["pending"], self.client_for(conv["tenant"]), conv["awb"]
        action = p["action"]
        values = {}
        try:
            if action == "address":
                tms.update_address(awb, p["line1"], p["landmark"], conv["city"], p["pincode"])
                self.store.event(conv, "tms_write", "address updated")
            if action == "reattempt" or (action == "address" and "day" in p):
                day = date.fromisoformat(p["day"])
                if (day, p["slot"]) not in self._slots():  # confirmed too late
                    conv["draft"].pop("day", None)
                    conv.update(pending=None, status="awaiting_customer")
                    return [self._say(conv, "ask_day")]
                tms.reattempt(awb, day, p["slot"], "confirmed by customer on chat")
                self.store.event(conv, "tms_write", f"re-attempt {p['day']} {p['slot']}")
                if action == "reattempt":
                    values = {"day": _day(p["day"]), "slot": p["slot"]}
            if action == "prepaid":
                tms.switch_to_prepaid(awb)
                self.store.event(conv, "tms_write", "payment mode prepaid")
            if action == "rto":
                tms.confirm_rto(awb, "customer confirmed on chat")
                self.store.event(conv, "tms_write", "RTO confirmed")
        except TMSUnknownOutcome:
            conv["status"] = "needs_human"  # pending is kept: retry reuses the same key
            self.store.event(conv, "tms_write_unknown", action)
            return [self._say(conv, "noted")]
        except TMSError as e:
            if action == "address" and e.status in (400, 422):
                conv["draft"].pop("pincode", None)
                conv.update(pending=None, status="awaiting_customer")
                self.store.event(conv, "tms_rejected", "address")
                return [self._say(conv, "unserviceable", pincode=p["pincode"])]
            conv["status"] = "needs_human"
            self.store.event(conv, "tms_write_failed", f"{action}: {e.status}")
            return [self._say(conv, "noted")]
        conv.update(pending=None, draft={}, status="resolved", outcome=action, done_values=values,
                    resolved_at=time.time())
        replies = [self._say(conv, "done_" + action, **dict(values))]
        if action == "address" and "day" in p:  # say the booking too
            replies.append(self._say(conv, "done_reattempt", day=_day(p["day"]), slot=p["slot"]))
        return replies

    def _opt_out(self, conv):
        self.store.opt_out(conv["tenant"], conv["phone_hash"])  # local block first
        conv.update(status="opted_out", pending=None)
        self.store.event(conv, "opted_out")
        try:
            self.client_for(conv["tenant"]).opt_out(conv["awb"])
            self.store.event(conv, "tms_write", "opt-out")
        except TMSError:
            conv["optout_unsynced"] = True
            self.store.event(conv, "tms_write_unknown", "opt-out")
        return [self._say(conv, "opted_out")]

    def _handoff(self, conv, why):
        conv.update(status="needs_human", pending=None)
        self.store.event(conv, "handoff", why)
        return [self._say(conv, "handoff")]

    # ---------- reminders and retries ----------
    def tick(self, after_seconds):
        """One reminder, then hand to ops. Also re-sends unsynced opt-outs."""
        for row in self.store.all():
            with self.locks[(row["tenant"], row["awb"])]:
                conv = self.store.get(row["id"])
                if conv.get("optout_unsynced"):
                    try:
                        self.client_for(conv["tenant"]).opt_out(conv["awb"])
                        conv["optout_unsynced"] = False
                        self.store.save(conv)
                    except (TMSError, KeyError):
                        pass
                if conv["status"] not in ("awaiting_customer", "confirming"):
                    continue
                if time.time() - conv["updated"] < after_seconds:
                    continue
                if self.store.is_opted_out(conv["tenant"], conv["phone_hash"]):
                    continue
                if not conv["reminded"]:
                    conv["reminded"] = True
                    self.store.event(conv, "reminder_sent")
                    self._send(conv, [self._say(conv, "reminder")])
                else:
                    conv["status"] = "needs_human"
                    self.store.event(conv, "handoff", "no reply after reminder")
                self.store.save(conv)


def _day(iso):
    return date.fromisoformat(iso).strftime("%a %d %b")
