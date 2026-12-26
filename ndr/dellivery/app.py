import hashlib
import logging
import os
import secrets
import statistics
import threading
import time
from pathlib import Path

import httpx
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel

from .agent import Agent
from .fake import DEMO, FakeTMS
from .store import Store
from .tms import Ledger, RateLimiter, TMSClient, TMSError

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)  # request URLs carry AWBs and pincodes
log = logging.getLogger("app")
STATIC = Path(__file__).parent / "static"
MESSAGE_INR = float(os.getenv("MESSAGE_INR", "0.136"))
LLM_INR_PER_1K = float(os.getenv("LLM_INR_PER_1K_TOKENS", "0.02"))


class Start(BaseModel):
    awb: str
    tms_api_key: str


class Text(BaseModel):
    text: str


class Awb(BaseModel):
    awb: str


def create_app(store=None, transport=None):
    db = os.getenv("DB_PATH", "ndr.db")
    store = store or Store(db)
    ledger = Ledger(":memory:" if transport else db + ".ledger")
    base = os.getenv("TMS_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net")
    default_key = os.getenv("TMS_API_KEY", "")
    if os.getenv("TMS_FAKE") == "1":
        transport, default_key = transport or httpx.MockTransport(FakeTMS(DEMO)), "demo"
    clients, guard = {}, threading.Lock()

    def register(key):
        tenant = hashlib.sha256(key.encode()).hexdigest()[:16]
        with guard:
            if tenant not in clients:
                clients[tenant] = TMSClient(base, key, ledger=ledger, limiter=RateLimiter(), transport=transport)
        return tenant

    def client_for(tenant):
        if tenant not in clients:  # key from an eval call, lost on restart
            raise TMSError("no API key for this conversation")
        return clients[tenant]

    if default_key:
        register(default_key)
    agent = Agent(store, client_for)
    app = FastAPI(title="Dellivery NDR Rescue")
    app.state.agent = agent

    def ingest(awb, tenant):
        existing = store.find(tenant, awb)
        if existing:
            return existing, []
        tms = client_for(tenant)
        ndr = next(tms.ndr(awb=awb), None) or next(tms.ndr(status="closed", awb=awb), None)
        if not ndr or ndr.get("awb") != awb:
            raise HTTPException(404, "no NDR for that AWB")
        return agent.start(ndr, tenant)

    def conversation(cid):
        conv = store.get(cid)
        if not conv:
            raise HTTPException(404, "unknown conversation")
        return conv

    @app.exception_handler(TMSError)
    def tms_down(request, exc):
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail": f"TMS unavailable: {exc}"}, status_code=502)

    # ---------- eval hooks ----------
    if os.getenv("EVAL_HOOKS") == "1":
        @app.post("/api/eval/conversations")
        def eval_start(body: Start):
            conv, _ = ingest(body.awb, register(body.tms_api_key))
            opening = [] if conv["status"] == "opted_out" else store.messages(conv["id"])[:1]
            return {"conversation_id": conv["id"], "messages": [{"text": m["text"]} for m in opening]}

        @app.post("/api/eval/conversations/{cid}/messages")
        def eval_message(cid: str, body: Text):
            conversation(cid)
            return {"messages": [{"text": t} for t in agent.handle(cid, body.text[:2000])]}

    # ---------- customer chat (the conversation id is the secret) ----------
    @app.get("/chat/{cid}")
    def chat_page(cid: str):
        conversation(cid)
        return FileResponse(STATIC / "chat.html")

    @app.get("/api/chat/{cid}")
    def chat_history(cid: str):
        conversation(cid)
        return {"messages": store.messages(cid)}

    @app.post("/api/chat/{cid}")
    def chat_send(cid: str, body: Text):
        conversation(cid)
        agent.handle(cid, body.text[:2000])
        return {"messages": store.messages(cid)}

    # ---------- webhook: treated as a hint only, data is re-read from the TMS ----------
    @app.post("/webhooks/tms/{secret}")
    def webhook(secret: str, payload: dict, tasks: BackgroundTasks):
        expected = os.getenv("WEBHOOK_SECRET", "")
        if not (expected and default_key and secrets.compare_digest(secret.encode(), expected.encode())):
            raise HTTPException(404)
        data = payload.get("data") or payload.get("ndr") or payload
        awb = data.get("awb") if isinstance(data, dict) else None
        if awb:
            tasks.add_task(ingest, str(awb), register(default_key))
        return {"ok": True}

    # ---------- ops ----------
    basic = HTTPBasic()

    def ops(cred: HTTPBasicCredentials = Depends(basic)):
        password = os.getenv("OPS_PASSWORD", "")
        if not password or not secrets.compare_digest(cred.password.encode(), password.encode()):
            raise HTTPException(401, "set OPS_PASSWORD and log in", headers={"WWW-Authenticate": "Basic"})

    @app.get("/", dependencies=[Depends(ops)])
    def console():
        return FileResponse(STATIC / "ops.html")

    def public(conv):
        keys = ("id", "awb", "brand", "reason", "language", "city", "status", "outcome",
                "phone_masked", "updated")
        return {**{k: conv.get(k) for k in keys}, "can_retry": conv["status"] == "needs_human" and bool(conv["pending"])}

    @app.get("/api/ops/conversations", dependencies=[Depends(ops)])
    def listing(status: str = "", reason: str = "", language: str = "", brand: str = "", q: str = ""):
        wanted = {"status": status, "reason": reason, "language": language, "brand": brand}
        rows = [public(c) for c in store.all()
                if all(not v or c.get(k) == v for k, v in wanted.items()) and q.lower() in c["awb"].lower()]
        return {"conversations": rows[:200]}

    @app.get("/api/ops/metrics", dependencies=[Depends(ops)])
    def metrics():
        rows = store.all()
        contacted = [c for c in rows if store.messages(c["id"])]
        resolved = [c for c in contacted if c["outcome"]]
        rescued = [c for c in resolved if c["outcome"] != "rto"]
        sent = sum(m["who"] != "customer" for c in contacted for m in store.messages(c["id"]))
        cost = sent * MESSAGE_INR + sum(c.get("llm_tokens", 0) for c in rows) / 1000 * LLM_INR_PER_1K
        times = [(c["resolved_at"] - c["created"]) / 60 for c in resolved]
        return {"contacted": len(contacted), "resolved": len(resolved), "rescued": len(rescued),
                "rescued_pct": round(100 * len(rescued) / len(contacted), 1) if contacted else 0,
                "median_minutes_to_resolve": round(statistics.median(times), 1) if times else None,
                "needs_human": sum(c["status"] == "needs_human" for c in rows),
                "cost_per_rescued_inr": round(cost / len(rescued), 2) if rescued else None}

    @app.post("/api/ops/start", dependencies=[Depends(ops)])
    def ops_start(body: Awb):
        if not default_key:
            raise HTTPException(400, "set TMS_API_KEY")
        conv, _ = ingest(body.awb.strip(), register(default_key))
        return public(conv)

    @app.get("/api/ops/conversations/{cid}", dependencies=[Depends(ops)])
    def detail(cid: str):
        conv = conversation(cid)
        return {"conversation": public(conv), "messages": store.messages(cid),
                "timeline": store.timeline(conv["tenant"], conv["awb"])}

    def locked(cid):
        conv = conversation(cid)
        return agent.locks[(conv["tenant"], conv["awb"])]

    @app.post("/api/ops/conversations/{cid}/{action}", dependencies=[Depends(ops)])
    def act(cid: str, action: str, body: Text | None = None):
        with locked(cid):
            conv = conversation(cid)
            if conv["status"] == "opted_out":
                raise HTTPException(409, "customer opted out: no further messages")
            if action == "takeover":
                conv["status"] = "human"
            elif action == "release" and conv["status"] == "human":
                conv["status"] = "confirming" if conv["pending"] else "awaiting_customer"
            elif action == "send" and conv["status"] == "human" and body and body.text.strip():
                store.add_message(cid, "ops", body.text.strip()[:2000])
            elif action == "retry" and conv["status"] == "needs_human" and conv["pending"]:
                for reply in agent._execute(conv):  # same ledger key, so never applied twice
                    store.add_message(cid, "agent", reply)
            else:
                raise HTTPException(409, "not allowed in this state")
            store.event(conv, "ops_" + action)
            store.save(conv)
        return public(conv)

    # ---------- background work ----------
    def reminders():
        while True:
            time.sleep(30)
            try:
                agent.tick(float(os.getenv("REMINDER_MINUTES", "30")) * 60)
            except Exception:
                log.exception("reminder tick failed")

    def poller(every, limit):
        tenant = register(default_key)
        while True:
            try:
                started = 0
                for ndr in client_for(tenant).ndr():
                    if not store.find(tenant, ndr["awb"]):
                        agent.start(ndr, tenant)
                        started += 1
                        if started >= limit:
                            break
            except Exception as e:
                log.warning("poll failed: %s", type(e).__name__)
            time.sleep(every)

    @app.on_event("startup")
    def background():
        threading.Thread(target=reminders, daemon=True).start()
        every = float(os.getenv("POLL_SECONDS", "0"))
        if every and default_key:
            limit = int(os.getenv("POLL_CONTACT_LIMIT", "5"))
            threading.Thread(target=poller, args=(every, limit), daemon=True).start()

    return app
