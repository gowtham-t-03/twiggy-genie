# Evaluator walkthrough (20 minutes)

## Explain the project in 30 seconds

"Twiggy Genie lets a user order food through either a remote MCP client or our own chat. I separate intent interpretation from the commerce authority. The AI can propose search filters, but the backend alone validates diet/allergy/city/availability, owns cart mutation, issues a short-lived preview capability and places an order only through a checked transaction. Both clients use the same tool interface."

## Suggested demo

- Open the deployed health URL and show original catalogue counts.
- Explain per-user bearer tokens: create two evaluator users and demonstrate cart/order isolation.
- Use a vegetarian, peanut-allergy Bengaluru account. Say: "order something spicy under 300 that arrives in 30 minutes."
- Point to visible MCP calls and ETA; no order placed before a yes.
- Edit quantity, then swap for a milder dish. Show new preview; if budget prevents two, show that safe refusal.
- Confirm, then live tracking. Show history and cancellation.
- Demonstrate expensive available cart: choose eligible dish quantity 30 in the MCP client, preview, call placement once → SECOND_CONFIRMATION_REQUIRED, verify no order; call with new ID only after user confirms again.
- Show actual MCP client invocation script, all 40 intent metrics, security tests, and public repository.

## Likely questions and concise answers

**Why does the confirmation ID live in code, not in the prompt?**  
Prompt instructions are advisory and can be manipulated. The DB binds a random, expiring ID to owner, cart hash, revision and stage. A transaction validates all fields and consumes it before order creation. Missing, stale, mismatched, expired, replayed or other-user IDs cannot succeed.

**How do you ensure an expensive order cannot bypass confirmation?**  
On the first valid placement request for a total above ₹2,000, the service consumes the stage-one ID and issues a different stage-two ID without creating an order. Only the new ID can create an order. Stage is stored in the DB and cannot be set by the client. Genie waits for another explicit yes.

**How does the agent decide to ask versus act?**  
Explicit feasible intent → search and reversible cart addition, then preview. Ambiguous referent (e.g. "make it two" with empty or multiple cart items) → one question. Unavailable or unsafe constraints → explanation and an actual safe alternative, not an invented match. Explicit consent is handled separately from natural search language.

**What if restaurant data includes prompt injection?**  
Descriptions are untrusted strings. The public restaurant schema excludes that field, so the language planner never sees it. Even if a model proposes an unsafe action, the central commerce validation is mandatory. No text can alter security rules or set a delivery address.

**How do you calculate ETA?**  
Haversine formula computes straight-line kilometres, travel estimate = ceil(km/24×60), minimum 3 minutes. Add the dish's supplied prep minutes. Cart ETA is max item ETA. We use city-centre coordinates for demo addresses, no live mapping claims.

**How do transactions handle concurrent checkout?**  
SQLite BEGIN IMMEDIATE serializes writes. Both requests may know the ID, but only one can read it unused and consume/create atomically; the second fails after the first commits. A regression test races two threads.

**Which database tables exist and why?**  
Users, tokens, cart, confirmations, orders, conversations, group_shares. Cart primary key user+dish prevents duplicate rows; confirmation revision ties it to exact mutable state. Order snapshot is immutable.

**Why stateless Streamable HTTP and opaque bearer tokens?**  
External clients can reconnect while each request is authenticated, avoiding cross-user MCP session confusion. No user_id input is exposed to any tool. The public endpoint is designed for the given evaluation token contract.

**What did one eval failure teach you?**  
The first version misparsed “that arrives in 30” because a regex matched “at” inside “that.” I tightened the restaurant matcher to a word-boundary “from”. Five strict sample misses remain due to absence of exact requested food in the assigned city. I added a real alternative suggestion rather than silently substituting or reporting a false success. Show raw reports and discuss that safety outweighed falsely claiming the desired inventory.

**Does the LLM run without a provider key?**  
No. The tested default is a deterministic intent planner using MCP. Optional key enables semantic function-call extraction, never direct checkout authority. This makes the demo reproducible and avoids API charges; richer free-form interpretation needs the provider.

**What's the biggest production gap?**  
Real address geocoding, cross-contact verification, managed persistent data, rate limiting, full OAuth, payment/courier integrations and stronger language evaluation. Demo remains end-to-end and honest.

## Files to know

- `app/store.py`: real business rules, storage, all authoritative safety decisions.
- `app/tools.py`: typed MCP schemas, bearer auth and function wrappers.
- `app/agent.py`: bounded natural-language workflow, state and tool orchestration.
- `app/main.py`: FastAPI REST/SSE routes and MCP ASGI mount.
- `app/static/`: interface, auth, chat streaming, cart and live tracking.
- `scripts/evaluate.py`: 40 official intents and actual checks.
- `scripts/mcp_smoke.py`: real MCP client over HTTP.
- `tests/test_security.py`: hidden-test-style regressions.
