# Dellivery NDR Rescue

Reaches customers after a failed COD delivery, fixes the problem on a WhatsApp-style chat, and writes the result back to the TMS.

- Live app: https://dellivery-ndr-rescue-7zr4.onrender.com
- > Chrome may show a "Dangerous site" warning, probably because the fictional name resembles a real courier. A review has been requested from Google. This demo uses test data only.
- Architecture: [ARCHITECTURE.md](ARCHITECTURE.md)
- Discovery note: [docs/discovery.md](docs/discovery.md)

## Test logins
| Screen | Login |
|---|---|
| Ops console `/` | username `reviewer`, password `dellivery-demo-2026` (demo only, sandbox data) |
| Customer chat `/chat/{id}` | no login; open it from the console ("Customer chat") |
| Eval hooks `/api/eval/...` | no login; send your own sandbox key as `tms_api_key` (needs `EVAL_HOOKS=1`) |

## Setup
Run locally with the built-in fake TMS:
```
pip install -r requirements.txt
TMS_FAKE=1 OPS_PASSWORD=change-me uvicorn main:app --port 8000
```
Open http://localhost:8000 and start `DEMO0` to `DEMO4`.

Against the sandbox:
1. `POST https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants` with `{"name": "..."}` to get a key.
2. Set the variables in [.env.example](.env.example) (export them; the app does not read a `.env` file).
3. Optional webhook: set `WEBHOOK_SECRET` and register `https://<host>/webhooks/tms/<secret>` via `POST /v1/webhooks`.

Deploy with Docker, **one instance and one worker**. Mount a disk and point `DB_PATH` at it to keep data across restarts.
```
docker build -t ndr . && docker run -p 8000:8000 --env-file .env ndr
```

Tests and evaluation:
```
python -m pytest -q
python -m eval.run_eval data/sample_conversations.jsonl   # file from the pilot pack, not committed
```

## Feature status
| Item | Status |
|---|---|
| M1 Discovery note | Done |
| M2 TMS client: retries, rate limit, pagination, idempotency | Done; lost-response case covered by tests against a fake TMS |
| M3 Agent: five failure reasons, four languages, confirmation, one reminder | Done; reminder not observed on the deployed app |
| M4 Write-back and timeline | Done; checked on the sandbox |
| M5 Ops console: filters, conversation view, takeover, metrics | Done; takeover not exercised on the deployed app |
| M6 Safety: PII masking, no promises, STOP | Done; STOP checked on the sandbox |
| G1 Eval harness and cost | Done |
| G2 Per-brand config | Partial: allowed actions, languages, support contact. No tone setting |
| Bonus: pincode serviceability check | Done |
| Bonus: Tamil and Hindi script replies | Done; not reviewed by a native speaker |
| Bonus: voice call | Not built |
| Webhook receiver | Built; not tried with the sandbox |
| Optional LLM fallback | Built; never run against a real model (deployment uses rules only) |

## Evaluation
300/300 sample conversations give the gold action and fields (clock fixed to a Monday, fake TMS). The rules were written against these samples, so this is a regression check, not an accuracy estimate.
Messaging cost on the samples: about Rs 0.61 per rescued shipment at an assumed Rs 0.136 per message, excluding provider fees and hosting.

## Sandbox status
`POST /v1/sandbox/tenants` returned HTTP 500 for part of 26 Dec 2026; a key was obtained later that day. The deployed app was then run against the real sandbox: re-attempt, address update, prepaid switch and RTO were each recorded once in the shipment timeline (checked with `GET /v1/shipments/{awb}`). Opt-out was also confirmed (`opted_out: true`), and the eval hooks completed a re-attempt conversation on the deployed app.

## Known limits
- Web chat only, no real WhatsApp.
- "Rescued" means a fix was written to the TMS, not that the parcel was delivered.
- Time to resolve is counted from first contact, not from the failed attempt.
- Without a persistent disk, a restart loses local data, including the local opt-out list.
- Chat data is not encrypted and has no retention policy.

## AI usage log
| Date | Tool | Used for | Human part |
|---|---|---|---|
| 26 Dec 2026 | Claude (Anthropic) | Wrote the code, tests, eval harness, discovery note, this README and ARCHITECTURE.md from the pilot pack; guided deployment and debugging | Supplied the brief and pack, set up GitHub, Render and the sandbox key, uploaded files, ran the live sandbox tests |

The product itself sends only fixed template messages; no AI-generated text reaches customers.
