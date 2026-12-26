# Discovery note: NDR rescue pilot

## Users
| User | Needs |
|---|---|
| NDR desk (40 people, Gurugram; lead Fatima) | Stop routine calling; see and take over hard cases |
| Ops head (Ritu) | Proof of rescues and cost per rescue |
| TMS engineer (Karan) | No load spikes, no duplicate writes |
| COD customers of D2C brands | Fix the delivery in their own language, or be left alone |
| Couriers | Each re-attempt appears once on the run |

## Today
Failed attempt -> NDR in TMS -> desk calls from a spreadsheet -> reaches about 35%, usually after the shipment is already marked for return. About 18% of COD shipments fail first attempt. Each RTO costs the brand Rs 150-200.

## Pilot flow
NDR (poll; webhook as a hint) -> one opening message per shipment -> customer states a fix -> agent repeats it back -> on "yes", write to TMS -> timeline. No reply: one reminder, then the desk.

## What the data shows (2,000 sandbox events)
- Reasons: not reachable 38%, address 23%, future delivery 14%, refused 13%, COD not ready 12%.
- Preferred language: Hindi 34%, missing 31%, English 23%, Tamil 13%. A city-based default is needed for the missing third.
- All are COD; attempts are 1 or 2.

## Success metrics
| Metric | Definition | Baseline | 4-week target |
|---|---|---|---|
| RTO rate, pilot brands | RTO / shipments dispatched COD | 31% | below 24% |
| Re-attempt success | delivered / agent-booked re-attempts | unknown, measure week 1 | above 70% |
| Time to resolve | median, failed attempt to TMS write | unknown | under 2 h |
| Reach | NDRs messaged within 30 min | about 35% reached by phone | 95% messaged; reply rate tracked separately |
| Cost per rescued shipment | messaging + LLM / rescued | n/a | under Rs 10 |

The console's "rescued %" means a fix was written to the TMS. It is **not** a delivery. RTO rate and re-attempt success need delivery status joined back from the TMS, which the pilot does not do yet.

To attribute any change to the agent, hold out a random 10-20% of NDRs for the desk's current process.

## Scope
In: chat in English, Hindi, Hinglish, Tamil; re-attempt, address with pincode check, prepaid switch, RTO, opt-out; reminder; console with takeover; per-brand allowed actions and languages.

Not in: real WhatsApp (needs a business account and approved templates), voice calls, payment collection (the TMS sends the link), discounts or refunds, forward-delivery tracking, agent-written free text.

## Decisions and trade-offs
- **Rules and fixed templates, LLM only as an optional classifier.** Cheap, predictable, cannot promise anything. Cost: weaker on unusual phrasing, which goes to "please rephrase", then the desk.
- **Confirm before every write.** One extra message, far fewer wrong reschedules.
- **Addresses never go to an LLM.** Parsed locally; legal constraint.
- **One process, SQLite.** Enough for a pilot; not for horizontal scaling.

## Risks
| Risk | Mitigation / status |
|---|---|
| Duplicate or lost write | Idempotency-Key stored before sending; unknown outcome goes to the desk and success is never claimed |
| Wrong reschedule or wrong RTO from misreading | Read-back and explicit yes; timeline; takeover |
| 30 req/min is a hard ceiling (about 10 resolutions/min at 3 calls each), shared with polling | Ask Karan for a higher limit before rollout |
| Webhook drops events | Polling is the source of truth |
| Rule parser overfit to samples | 300/300 is in-sample; review real transcripts daily in week 1 |
| PII at rest in the chat database | Restricted console; retention and encryption not built |
| Restart loses eval-supplied API keys | Production uses the configured key |

## Open questions
1. Exact hours of each slot? (Assumed ending 12:00, 16:00, 20:00.)
2. Courier-run cut-off for a same-day re-attempt?
3. Does an address update also need a re-attempt booked? (Currently only if the customer gives a time.)
4. NDR volume per day, to size the rate limit?
5. Who owns the desk queue outside working hours?

## Week 1 of a real rollout
Reply rate and time to reply by language; share of messages not understood; read-backs answered "no"; writes with unknown outcome; duplicate courier entries (target zero); re-attempt success against the hold-out; opt-out rate.
