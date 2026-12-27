# Twiggy Genie ✦

**Order food from any MCP-capable AI assistant, or Genie’s own web chat.**

Twiggy Genie is an end-to-end food ordering prototype for India AI Open, Round 2. It uses the original contest catalogue: 120 restaurants, 3,000 dishes, 6 cities, 40 evaluation intents. No catalogue ID or price has been fabricated or changed.

## Run locally

Python 3.12 recommended. From the repository root:

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Open **http://localhost:8000**. Try a demo profile or sign up; the app uses a newly created user and persistent SQLite state. API docs: http://localhost:8000/docs. Health: http://localhost:8000/api/health.

Docker alternative:

```bash
docker build -t twiggy-genie .
docker run --rm -p 8000:8000 -v twiggy-state:/app/state twiggy-genie
```

### Deploy to Render

1. Create a fresh **public GitHub repository** and push this directory (not its ZIP).
2. In Render, create a **Web Service** connected to that repository, select Docker, and use the root Dockerfile. Alternatively use the included Blueprint (`render.yaml`).
3. The container binds `0.0.0.0:$PORT`. Set the health path to `/api/health`. The server reads Render's external URL or an explicit `PUBLIC_URL=https://your-service.onrender.com` for MCP host validation.
4. No LLM key is needed for the default tested mode. Optional variables are documented in `.env.example`.
5. Open the service URL and test the health endpoint, a browser checkout, and the actual deployed MCP endpoint using the smoke test below. Then run `python scripts/evaluate.py --url https://your-service.onrender.com`.

Render documents [Docker deployment](https://render.com/docs/docker), [public web services](https://render.com/docs/web-services), and [persistent disks](https://render.com/docs/disks). **Important:** without a persistent disk, SQLite data is ephemeral on the host. For durable user accounts/orders mount a supported persistent disk at `/app/state` and keep `TWIGGY_DB=/app/state/twiggy.db`. The evaluator can create fresh isolated users on every run. Production would move to managed PostgreSQL and rate-limit the evaluator endpoint.

## Required evaluator contract

Mint a new user and token:

```bash
curl -X POST http://localhost:8000/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

Copy the returned `token`. It is an opaque bearer token, not a shared admin key. Every call is scoped to that user. Diet aliases `veg`, `vegetarian`, `jain`, `nonveg` work; the default address is the city centre if not specified.

**MCP URL:** `http://localhost:8000/mcp` (or your public HTTPS base + `/mcp`).

**Transport:** Streamable HTTP, official Python MCP SDK, stateless, JSON responses, bearer auth. Use MCP Inspector, Cursor, or a client that supports custom bearer headers. For Inspector, select Streamable HTTP, enter the URL, and provide the authorization header. For a verifiable client from terminal:

```bash
python scripts/mcp_smoke.py http://localhost:8000
```

The smoke script uses the official client over a real HTTP socket, mints a fresh token, enumerates all tool schemas, performs search/menu/add/preview, verifies an invalid confirmation fails, places, tracks and cancels. No browser cookie is needed.

An example remote-MCP client configuration (syntax depends on the client):
```json
{
  "mcpServers": {
    "twiggy": {
      "type": "streamable-http",
      "url": "https://your-service.onrender.com/mcp",
      "headers": {"Authorization": "Bearer YOUR_USER_TOKEN"}
    }
  }
}
```

Never commit the token or an API key.

| MCP tool | Important parameters | Behavior |
|---|---|---|
| search_restaurants | query, cuisine, diet, veg, max_price, min_rating, max_eta_minutes, min_spice, max_spice, exclude_allergens, city | City-local eligible dishes; returns matching dish IDs and ETA |
| get_menu | restaurant_id | Original menu with dietary indicators and `safe` flag |
| add_to_cart | dish_id, quantity | Atomic validated cart addition |
| update_cart | dish_id, quantity | Set quantity; zero removes |
| view_cart | none | Current user cart and totals |
| preview_order | none | Validated snapshot and expiring confirmation ID |
| place_order | confirmation_id | Single-use validated capability; second ID if total > ₹2,000 |
| track_order | order_id | User-owned order and lifecycle |
| cancel_order | order_id | Cancel before out-for-delivery |

Use the order ID returned from placement. A preview does **not** place an order. A cart edit, profile change or new preview invalidates the old ID. Over ₹2,000 the first valid consent only produces a **second confirmation ID**, not an order; ask the user again and submit the new ID. One transaction serializes confirmation consumption and order creation.

## Mandatory and extra features

- **M1:** signup/login, scrypt password hashing with random salt, token hashes with expiration, user-specific carts/orders, editable diet/allergies/address/budget.
- **M2:** full original catalogue, cuisine/diet/allergen/price/rating/ETA/spice filters, Haversine distance + prep time ETA, static dataset availability, cart, order simulator and cancellation.
- **M3:** remote typed MCP tools with auth using official SDK. Preview IDs are opaque, expiring, single-use, owner/cart/profile bound.
- **M4:** chat streams tool events and messages, uses the same MCP client, handles quantities, safe swaps, confirmations, ambiguous requests and alternatives. Default deterministic intent planner; optional LLM function-call extraction.
- **M5:** restrictions enforced centrally; profile restrictions cannot be relaxed by search or text, raw restaurant descriptions never leave the data boundary, previews revalidate, >₹2,000 requires second approval.
- **M6:** all 40 provided intents exercised end-to-end, reproducible metrics.
- **G1–3:** streaming trace, repeat preference from a previous order, real-time order state changes via SSE.
- **Bonus:** voice input/output using browser speech APIs (availability/permissions depend on browser); common Hinglish request/confirmation patterns; expiring/revocable add-only group links guarded by host budget and diet; time-of-day suggestions.

### Model configuration

The challenge permits any stack. This build uses a **deterministic, bounded intent parser by default**, so the public demo does not depend on a paid provider or outage. It calls the same MCP tools as outside assistants, and never fabricates a tool result. For expanded natural-language coverage, configure `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY` for an OpenAI-compatible provider supporting function calls. The optional planner can propose search filters via `extract_order_filters`; it cannot issue placement, weaken explicit numeric/allergen constraints, or alter a profile. A provider failure falls back to deterministic parsing. The optional provider path has not been exercised with a live key.

### Automated evaluation results (local, no external model)

Run:

```bash
python -m unittest tests.test_security
python scripts/evaluate.py
python scripts/mcp_smoke.py http://localhost:8000
```

Measured on the supplied 40-intent dataset; `scripts/evaluate.py` creates an isolated new user per sample and drives the real HTTP chat and MCP transport. It checks actual cart items, initial absence of orders, first and second consent gates, and final status. It does not provide the expected results to the agent.

| Metric | Measured result |
|---|---:|
| Regression tests passed | 13 |
| Intents executed | 40 |
| Strict task successes | 35 |
| Strict success rate | 87.5% |
| Observed constraint violations | 0 |
| Mean MCP calls per intent (includes consent turn) | 4.92 |
| Mean end-to-end latency | 676.0 ms |
| Model cost | $0.00 (local deterministic planner) |

The five strict misses are **not silently counted as successes**: intents 5 and 29 request biryani in Pune, 15 requests chicken biryani in Delhi, and 20/34 request dessert in Mumbai/Hyderabad. The supplied catalogue has no open restaurant supplying the requested dish/cuisine in those cities; Genie offers a safe alternative or asks to revise, rather than inventing inventory. In particular intent 5's high-priced exact dish is unavailable, but the independent high-value flow regression test proves two fresh confirmations for an actually available order. An improvement after the initial eval was to offer a real safe alternative on no-match and fix a regex that initially mistook “that arrives in 30” for a restaurant name.

The full report is committed as `reports/eval_report.json`. Latency varies with machine/network. For deployed LLM mode, provider cost requires configured pricing/usage reporting; no fake cost is reported.

## Demo sequence

1. Demo profile: Bengaluru, vegetarian, peanut allergy, ₹500 budget.
2. Ask “order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I am vegetarian.” Review the matching item and visible trace.
3. Try “make it two” (must stay under explicit budget or ask) and “swap for something less spicy.” Review the fresh preview.
4. Reply “yes” to place and watch the live order lifecycle. Try cancellation early.
5. Ask “order my usual again” after a non-cancelled previous order.
6. Optional bonus: create a shared group link and add a safe dish from another tab; existing confirmation becomes stale.
7. Run the external MCP smoke script and then the full eval script.

## Known limits / honest scope

- Address coordinates default to the selected city's centre unless explicit latitude/longitude are supplied through the profile API. Travel is estimated at 24 km/h, not live maps/traffic; no payment is collected.
- Dataset labels are supplemented with conservative name checks for obvious allergens (e.g. prawn, egg, peanut, paneer); actual kitchens require independent cross-contact confirmation.
- The simulator advances with elapsed time from persisted placement; it is not a real courier integration.
- Rule-based planner is intentionally bounded and cannot handle all arbitrary languages or complex multi-dish commands. Optional LLM interpretation requires a provider key; no API key is bundled.
- A single worker is recommended for the conversation lock and SQLite demo; checkout safety remains transactional in the database. Public test-token bootstrap exists because the challenge explicitly requires it; production requires rate limits and abuse controls.
- Voice depends on browser support. The frontend needs final manual browser verification after deployment.
- Auth is custom bearer tokens for evaluation, not a full dynamic OAuth authorization service.

See `DEPLOYMENT.md` for exact GitHub + Render steps, `ARCHITECTURE.md` for implementation details and `WALKTHROUGH.md` for the evaluator's questions.

## AI Usage Log

- ChatGPT assisted with architecture planning, source code generation,
  security guardrails, debugging, tests and documentation.
- I ran the application locally, tested ordering, allergy protection,
  double confirmation and live order tracking.
- I configured GitHub and Render deployment and executed the remote
  MCP smoke test and all 40 evaluation intents.
- AI-assisted implementation was used in accordance with the contest rules.
