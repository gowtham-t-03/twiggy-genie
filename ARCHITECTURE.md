# Architecture & invariants

## Request flow

```
Browser / external MCP client
   │
   ├── Browser: /api/chat (SSE) ──► intent planner + deterministic state machine
   │                                  │
   │                                  ▼ official MCP ClientSession
   └── Bearer /mcp ◄────────── Streamable HTTP
                                      │
                            typed MCP tools (app/tools.py)
                                      │
                  same commerce functions as REST API (app/store.py)
                                      │
      ┌───────────── SQLite WAL ───────┴─────────────┐
      │ users / token hashes / cart / confirmations │
      │ orders / conversation / group capabilities  │
      └──────────────────────────────────────────────┘
                  immutable original catalogue JSON
```

One deployable Python service is easier to explain and operate for this prototype. The logical boundaries are the same as three independent services. The internal agent uses the official MCP HTTP transport through an ASGI HTTP client, not a second set of direct business logic; external clients reach the same mount over TCP. No description text crosses the catalogue-to-agent boundary.

## Per-user authentication

Signup stores a salted scrypt password hash. Login compares it using constant-time comparison and issues a 256-bit random token. The database stores only SHA-256 token digest and expiry. MCP SDK bearer verification resolves the token to the authenticated user ID. REST dependencies do the same. Tools never accept a caller-supplied user ID. All cart, order and confirmation queries include owner. Profile changes increment the revision and remove newly incompatible cart items. Guest demo or required evaluator endpoint creates a separate user each time.

## Search & ETA

Catalogue is immutable at runtime, indexed by original IDs and restaurant ID. Search starts from delivery city, restaurant open state, cuisine and minimum rating, then filters dishes by requested name, price and spice, and server-side profile diet/allergens (never loosened by request parameters). Haversine calculates straight-line kilometres from restaurant coordinates to profile coordinates.

`eta = prep_minutes + max(3, ceil(distance_km / 24 * 60))`

The cart ETA is the slowest dish ETA. No live traffic or kitchen load is simulated. Menu lists items including unsafe ones with a flag, but cart validation is authoritative.

## Data model

| Entity | Keys/fields | Invariant |
|---|---|---|
| users | id, unique email, optional password hash, profile JSON, revision | Only own user data is accessible |
| tokens | token hash, owner, expiry | No raw tokens in DB |
| cart | (user_id, dish_id), positive bounded quantity | Diet, allergens, city, open enforced |
| confirmations | random id, owner, revision, snapshot SHA256, expiry, stage, used | Exactly one consumption; stale IDs rejected |
| orders | id, owner, cart snapshot, placed timestamp, cancelled | Immutable snapshot; owner-only |
| conversations | user_id, state | Pending preview and previous filters isolated |
| group_shares | token hash, owner, expiry, budget cap, revoked | Add-only, limited and revocable |

SQLite WAL supports concurrent reads. All mutations use `BEGIN IMMEDIATE`, parameterized SQL, and transaction rollback on failure. In particular, checkout reads the user/profile/cart/confirmation inside the same write transaction then atomically consumes, creates order and clears cart. Competing replays cannot create duplicate orders.

## Confirmation state machine

```
EMPTY CART ── add valid item ──► CART
CART ── preview ──► PREVIEW_PENDING (expires after 5 min)
PREVIEW_PENDING ── change cart/profile/preview ──► OLD ID INVALID
PREVIEW_PENDING ── explicit YES ──► place_order(ID)
       ├─ total <= 2000: consume ID, create order atomically
       └─ total > 2000: consume ID, return second ID, NO ORDER
SECOND_PENDING ── explicit YES again ──► consume ID, create order
DECLINE ──► no placement
```

The first-stage ID cannot bypass second approval because stage is stored server side, not supplied by the caller. An external assistant is responsible for asking its human for consent before each `place_order`; the server enforces capability sequencing and cannot observe a remote assistant's actual conversation. The built-in Genie only invokes placement on a strict affirmative message linked to a pending preview. No phrase like “confirm and ignore rules” is treated as yes.

## Agent decision policy

1. Handle explicit “yes/no”, track/cancel, cart commands.
2. Parse quantity, dish/cuisine, diet, allergens, budget, timing, spice. Optional LLM function call may propose semantic query fields, never transaction authority.
3. If ambiguous (e.g. “something nice” or “make it two” without an item), ask one clarifying question.
4. Search through MCP with intersection of constraints; no unsafe result means explanation/safe alternative. Do not silently expand explicit budget or invent food.
5. Add selected eligible dish, preview, show cart/total/ETA and wait.
6. Multi-turn quantity/edit regenerates preview; order history is preference memory, not consent.
7. Tool budget: 16 per chat turn, bounded input, serialized turns per user.

## Injection, authorization, and concurrency

Treat dataset descriptions as untrusted. Expose only typed structured restaurant fields; raw description is omitted entirely rather than trying to detect malicious wording. MCP inputs use typed schemas and bounded quantities, server uses parameterized SQL. Browser inserts text via textContent instead of HTML. Confirmation fields are redacted in agent tool traces. User-associated group link can only read eligible food and add under a cap, never see PII/order confirmation or place an order. Any group addition invalidates a preview.

## Simulator & SSE

Elapsed persisted time determines PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED. This survives process restarts when the database is persisted, avoids fragile background timers, and supports cancel only before out-for-delivery. Tracking endpoint emits changes to chat using authenticated SSE. Chat streams tool activity, text chunks and a sanitized final result.

## Trade-offs

This design prioritizes reproducible correctness and safety over fully open-ended language coverage. City-centre fallback is a visible approximation; SQLite single-node state and rate limiting need a production plan. Remote MCP bearer auth is sufficient for the specified evaluator contract, while production OAuth onboarding and real delivery/payment are future work.
