# Dellivery NDR Rescue

Reaches customers after a failed COD delivery, fixes the problem on chat, writes it back to the TMS.

```
TMS (poll / webhook) -> Agent -> web chat -> TMS write-back
                          |-> SQLite (conversations, timeline, idempotency ledger) -> ops console
```

## Run locally (no TMS needed)
```
pip install -r requirements.txt
TMS_FAKE=1 OPS_PASSWORD=change-me uvicorn main:app --port 8000
```
Open http://localhost:8000 (any user name), start `DEMO0`..`DEMO4`, open "Customer chat".

## Against the sandbox
1. Create a key: `POST {TMS_BASE_URL}/v1/sandbox/tenants` with `{"name": "..."}`.
2. Set `TMS_API_KEY` and `OPS_PASSWORD` (see `.env.example`; export the variables, the app does not read `.env` itself).
3. `EVAL_HOOKS=1` enables `/api/eval/...`. `POLL_SECONDS=300` turns on polling.
4. Webhook: set `WEBHOOK_SECRET` and register `https://<host>/webhooks/tms/<secret>` with `POST /v1/webhooks`.

## Deploy
Any Docker host, **one instance, one worker**, with a persistent disk for `DB_PATH`.
```
docker build -t ndr . && docker run -p 8000:8000 --env-file .env ndr
```

## Test and evaluate
```
python -m pytest -q
python -m eval.run_eval data/sample_conversations.jsonl   # file from the pilot pack
```
Current: 300/300 actions and fields match, clock fixed to a Monday, fake TMS. The rules were written against these samples, so treat this as a regression check, not accuracy.
Messaging cost: about Rs 0.61 per rescued shipment at Rs 0.136 per message, excluding provider fees and hosting.

## Safety
- All customer text comes from fixed templates.
- The optional LLM (`LLM_*`, OpenAI-compatible) only classifies; phone numbers and names are masked and address-like messages are never sent.
- Logs and timeline carry no names, phones or addresses. The chat database does.
- STOP blocks locally first, then calls the TMS opt-out.

## Not done
Real WhatsApp, voice calls, delivery-status feedback (true RTO rate), encryption and retention of chat data.

Discovery note: [docs/discovery.md](docs/discovery.md)

## Sandbox status
`POST /v1/sandbox/tenants` returned HTTP 500 for part of 26 Dec 2026; a key was obtained later that day. The deployed app was then run against the real sandbox: re-attempt, address update, prepaid switch and RTO were each recorded once in the shipment timeline (checked with `GET /v1/shipments/{awb}`). Opt-out was also confirmed (`opted_out: true`), and the eval hooks completed a re-attempt conversation on the deployed app.

Known limit: without a persistent disk, a restart loses local data, including the opt-out list.
