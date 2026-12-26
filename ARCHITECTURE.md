# Architecture

## Diagram
```mermaid
flowchart LR
  TMS[(TMS sandbox)]
  C[Customer web chat]
  O[Ops console]
  E[Eval hooks]
  subgraph App["FastAPI app, one process"]
    P[Poller / webhook] --> A[Agent orchestrator]
    R[Reminder loop] --> A
    A --> N["Rules: language and intent"]
    N -.->|unclear, masked| L["LLM classifier, optional"]
    A --> K[TMS client: rate limit, retry, idempotency]
    A --> D[(SQLite: conversations, messages, events, opt-outs)]
    K --> W[(SQLite: write ledger)]
  end
  C <--> A
  E <--> A
  O <--> A
  K <--> TMS
  TMS -.->|ndr created| P
  TMS --> P
```

| Module | Job |
|---|---|
| `dellivery/app.py` | HTTP routes, poller, reminder loop |
| `dellivery/agent.py` | Conversation state and decisions |
| `dellivery/nlu.py` | Language detection, intent, address parsing |
| `dellivery/messages.py` | All customer-facing text |
| `dellivery/tms.py` | TMS client and write ledger |
| `dellivery/llm.py` | Optional classifier and masking |
| `dellivery/store.py` | Persistence |

## Data model
| Table | Key fields | Notes |
|---|---|---|
| `conversations` | `id`, `tenant`, `awb` (unique per tenant), JSON `data` | `data` holds status, reason, language, pending action, draft, outcome, hashed and masked phone |
| `messages` | `conv`, `who` (agent, customer, ops), `text`, `at` | Contains what the customer typed |
| `events` | `tenant`, `awb`, `kind`, `detail`, `at` | Per-shipment timeline, no names, phones or addresses |
| `optouts` | `tenant`, `phone_hash` | Blocks later conversations for that number |
| `writes` (ledger file) | `tenant`, `awb`, `action`, `body`, `key`, `done`, `result` | One Idempotency-Key per intent |

`tenant` is a hash of the TMS API key, so data from different keys stays separate. Keys are held in memory only.

Conversation status: `awaiting_customer` -> `confirming` -> `resolved`. Other states: `closed` (abuse), `opted_out`, `needs_human`, `human` (taken over).

## Write safety
1. Nothing is written before the customer confirms.
2. The Idempotency-Key is saved before the first send and reused on every retry.
3. Only the latest intent per action is reused, so changing A to B and back to A sends three writes.
4. If the outcome stays unknown, the customer is not told it succeeded; the case goes to ops, who can retry with the same key.

## Trade-offs
| Choice | Gain | Cost |
|---|---|---|
| Rules and templates instead of an LLM agent | Predictable, cheap, cannot promise refunds | Weaker on unusual phrasing |
| Read-back before every write | Fewer wrong reschedules | One extra message |
| Addresses parsed locally, never sent to an LLM | Meets the legal constraint | Parser handles fewer formats |
| Polling as the source of truth, webhook as a hint | Dropped webhooks do not lose work | Uses the 30 requests per minute budget |
| One process with SQLite | Simple to run | No horizontal scaling; needs a persistent disk |

## Endpoints
| Method and path | Purpose |
|---|---|
| `POST /api/eval/conversations` | `{"awb","tms_api_key"}` -> `{"conversation_id","messages"}` |
| `POST /api/eval/conversations/{id}/messages` | `{"text"}` -> `{"messages"}` |
| `GET /chat/{id}`, `GET/POST /api/chat/{id}` | Customer chat |
| `GET /`, `/api/ops/...` | Ops console (password) |
| `POST /webhooks/tms/{secret}` | TMS events |
