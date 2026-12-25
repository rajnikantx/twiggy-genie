# Twiggy Genie

An AI-native food ordering platform built over **MCP (Model Context Protocol)**: a commerce backend with code-enforced safety guardrails, a remote Streamable HTTP MCP server, and **Genie** — a streaming web agent with real-time multilingual voice dictation, live order tracking, and group ordering.

- **Live Web App:** https://twiggy-genie-serk.onrender.com
- **Remote MCP Endpoint:** `https://twiggy-genie-serk.onrender.com/mcp`
- **Documentation:** [High-Level Design (HLD)](docs/HLD.md) · [Low-Level Design (LLD)](docs/LLD.md) · [Decisions & Trade-offs](docs/DECISIONS_AND_TRADEOFFS.md) · [Evals & Failure Analysis](docs/EVALS.md) · [Architecture Overview](ARCHITECTURE.md)

*(Hosted on Render's free tier with a scheduled `/readyz` keep-awake ping every 10 minutes; a cold start right after a deploy can take ~1 minute.)*

---

## How It Works (End-to-End Architecture)

![Twiggy Genie End-to-End Architecture](docs/images/architecture-end-to-end.jpg)

1. **Two equal entry points:** Users order either from the **Genie Web App** (streaming SSE chat, Realtime WebRTC voice, live cart & SSE tracker, group orders, Email/Password or Google OAuth 2.0) or from **any external MCP client** (Claude, Cursor, Cana, MCP Inspector) using `Authorization: Bearer <token>`.
2. **Genie uses `/mcp` with zero shortcuts:** Genie connects to the same **stateless Streamable HTTP `/mcp` server** using the caller's own token. Deterministic Python rules gate **Information-Only vs. Execution mode** (hiding cart mutation tools when browsing), clarifying questions, and **wait-for-yes confirmations** for order placement, cart replacement, and order cancellation.
3. **Code-enforced guardrails underneath every call:** Every search, cart edit, preview, and placement runs through pure Python guardrails + PostgreSQL transactions — enforcing diet, 7 allergens + synonyms/dish-name fallback, closed restaurants, prompt-injection sanitization, profile-locked delivery addresses, and atomic single-use `confirmation_id` + SHA-256 cart fingerprinting (`> ₹2,000` or over-budget double-confirmation).
4. **Live persistence & zero-worker simulation:** State lives in **PostgreSQL (17 tables)** alongside an in-memory read-only catalogue (120 restaurants, 3,000 dishes, 6 cities), an elapsed-time order simulator (`PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`), and cached Open-Meteo city weather.

> Deep dives: **[HLD](docs/HLD.md)** (system topology & request flows) · **[LLD](docs/LLD.md)** (DB ER schema, atomic SQL confirmation, guardrails & Genie state machine) · **[Decisions & Trade-offs](docs/DECISIONS_AND_TRADEOFFS.md)** · **[Evals](docs/EVALS.md)** (40-intent benchmark, 17 adversarial traps & failure fixes).

---

## Tech Stack

| Layer | Technologies & Implementation Details |
|---|---|
| **Backend & API** | Python 3.15, FastAPI, Uvicorn, Pydantic v2, `httpx2`, Server-Sent Events (SSE) |
| **MCP Server** | Official `mcp` Python SDK (`Streamable HTTP`, stateless JSON mode, 14 typed tools with `title` metadata) |
| **Database** | PostgreSQL (`psycopg3` + `psycopg_pool`, advisory-locked SQL migrations `001–006`, embedded `pixeltable-pgserver` for local dev/CI) |
| **AI & Voice** | OpenAI API (`gpt-5.4-mini` streaming tool calling) + OpenAI Realtime WebRTC transcription (`gpt-live-transcribe` / `gpt-4o-mini-transcribe`, batch + `SpeechRecognition` fallbacks) |
| **Auth & Security** | Scrypt password hashing (`N=2^15, r=8, p=3`), SHA-256 hashed Bearer tokens, `HttpOnly; SameSite=Lax` cookies + origin CSRF checks, Google OAuth 2.0 (Authorization Code + PKCE `S256`), strict CSP (`script-src 'self'`, `style-src 'self'`, `connect-src 'self'`, zero `innerHTML`), sliding-window rate limiting |
| **Frontend** | Zero-build HTML5, CSS3 (light/dark tokens), modular ES2022 JavaScript |
| **Testing & CI** | Pytest (**972 tests** against real PostgreSQL), Hypothesis property tests, 40-intent LLM eval + 17-trap adversarial MCP rehearsal, GitHub Actions CI |

---

## What It Delivers

### 1. Commerce Backend & Code-Enforced Guardrails
All safety rules live in deterministic Python underneath both the HTTP API and the MCP server, so neither Genie nor an external AI assistant can bypass them:
- **Catalogue & Search:** 120 restaurants and 3,000 dishes across 6 cities (**Bengaluru, Mumbai, Delhi, Hyderabad, Pune, Chennai**), searchable by cuisine, query, veg-only, price, spice level, rating, allergen exclusions, and delivery ETA (`prep_minutes + distance-based travel`). Closed restaurants cannot accept orders.
- **Diet & Allergen Enforcement:** Supports `veg`, `jain`, `eggetarian`, and `nonveg` diets plus all 7 dataset allergens (`gluten`, `tree_nut`, `peanut`, `soy`, `dairy`, `egg`, `shellfish`) with synonym expansion (`nuts`, `milk`, `wheat`, `prawns`, `moongfali`, `kaju`, `doodh`) and custom dish-name matching (`fish`, `sesame`). Checked on add, preview, and place.
- **Confirmation & Budget Gates:** `place_order` requires a valid, unexpired, single-use `confirmation_id` from `preview_order` whose SHA-256 cart fingerprint still matches. Orders above **₹2,000** or above the user's profile budget require an explicit second acknowledgement (`acknowledge_high_value: true`). Delivery always uses the stored profile address.
- **Prompt-Injection Defense:** Instruction-like text in restaurant descriptions is sanitized when loading the catalogue, and descriptions are stripped from tool results before reaching the model.
- **Order Lifecycle Simulator:** Deterministic elapsed-time status progression (`PLACED` → `ACCEPTED` → `PREPARING` → `OUT_FOR_DELIVERY` → `DELIVERED`) with cancellation allowed until out for delivery.

### 2. Remote MCP Server (`/mcp`)
- **Streamable HTTP** transport, stateless across restarts, authenticated per user via `Authorization: Bearer <token>`.
- **14 typed tools** (8 required contract tools + 6 extras) with Pydantic input/output schemas, human-readable MCP tool `title` labels, structured JSON results, actionable error codes, and per-call telemetry logged to PostgreSQL (`tool_calls`).
- Verified against the live deployment with **Cana**, `@modelcontextprotocol/inspector --cli`, and the official MCP Python client across the full search → cart → preview → place → replay-refusal → track → cancel lifecycle.

### 3. Genie Web Agent & Post-Sign-In Workspace
Genie talks to `/mcp` using the caller's own token — it has no private shortcut into the commerce core.
- **Email/Password & Google OAuth 2.0 Login:** Sign up or log in with email/password (scrypt-hashed) or one-click **Continue with Google** (Authorization Code + PKCE S256 + CSRF state cookie, linking verified emails to existing accounts).
- **3-Column Workspace:** Left sidebar with recent chat history (reopen, create, delete with styled confirmation modal), **Past orders** view (`GET /api/orders` with order IDs, live tracking & confirmed cancel actions), and **Profile** view (diet, pill allergen toggles, custom allergens, city, address, budget, log out); wide centered chat stage with collapsible tool traces, line-by-line restaurant/menu lists, and interactive order preview cards; right sidebar tabbed between **Cart (`N`) + live SSE order tracking** (with order-specific updates) and **Group order**. Light and dark themes with strict CSP (`script-src 'self'`, `style-src 'self'`, zero inline JS/CSS, zero `innerHTML`).
- **Deterministic Agent Gates:** The LLM is never given `place_order`, `preview_order`, or direct `cancel_order`. Code enforces read-only **Information-Only mode** on browsing/availability questions (hiding cart mutation tools), wait-for-yes confirmation on **order placement**, **cart replacement**, and **order cancellation** (`request_cancel_order`), high-value double-confirmation, off-topic refusal (`out_of_scope`), and buffered per-step token streaming so discarded drafts never flash on screen.
- **English, Hinglish & Devanagari Hindi:** Yes/no confirmations (`haan`, `nahi`, `हाँ`, `नहीं`), price caps (`250 ke andar`, `₹300 के अंदर`), ETA caps (`30 minute mein`, `25 मिनट में`), and allergen exclusions (`bina moongfali`, `बिना मूंगफली`) are enforced in code.
- **Real-Time WebRTC Voice Dictation & Read-Aloud:** Claude/ChatGPT-style live listening bar with audio-reactive equalizer bars, live timer, Stop-to-edit, Send-immediately, and Cancel controls. Streams microphone audio directly to OpenAI's Realtime Transcription API (`gpt-live-transcribe`, fallback `gpt-4o-mini-transcribe`) over **WebRTC** (SDP negotiated via `POST /api/voice/realtime` reusing `OPENAI_API_KEY`, keeping strict `connect-src 'self'` CSP intact) for sub-second word-by-word English, Hindi, and Hinglish transcription with real-time self-correction across Chrome, Edge, Brave, Firefox, and Safari — with automatic fallback to `POST /api/voice/transcribe` or browser `SpeechRecognition`. Read-aloud TTS auto-selects `hi-IN` or `en-IN`.
- **Preference Memory & Weather Suggestions:** Surfaces **`Your usual:`** (the user's most frequently ordered safe dish from past non-cancelled orders, re-checked against their current profile and open status) alongside time-of-day and live city weather suggestions (Open-Meteo, free, no key, cached 15 minutes).
- **Group Orders:** Host creates a group order and shares a 6-character code or direct invite link (`/?group=<CODE>`). Friends auto-join after sign-in and add dishes checked against each member's own diet and allergens; only the host can preview and place the combined order.

---

## Quick Start (Run Locally)

Tested on Python 3.15 (Windows & Linux). No external Postgres installation is required locally: when `DATABASE_URL` is unset, the app automatically starts an embedded PostgreSQL instance in `.data/pg`.

```bash
python -m venv .venv
source .venv/Scripts/activate        # Windows (Git Bash); macOS/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env                 # add OPENAI_API_KEY=... for Genie chat & server voice
uvicorn twiggy.main:app --port 8000
```

Open **http://localhost:8000**. On first start, the service runs SQL migrations and seeds the 120 restaurants and 3,000 dishes from `data/`. Without `OPENAI_API_KEY`, the web UI, commerce API, and `/mcp` all work normally; only Genie LLM replies and server-side voice transcription require it.

---

## Authentication & Test Token Contract

`POST /api/eval/token` creates a fresh user with the requested profile and returns a bearer token usable for both `/mcp` and `/api/*`. All fields are optional.

```bash
curl -s -X POST https://twiggy-genie-serk.onrender.com/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
# {"token": "twg_..."}
```

- **`diet`**: `veg` | `jain` | `eggetarian` | `nonveg` (default `nonveg`)
- **`allergens`**: list of strings (`gluten`, `tree_nut`, `peanut`, `soy`, `dairy`, `egg`, `shellfish`, plus common synonyms and custom names)
- **`city`**: `Bengaluru` | `Mumbai` | `Delhi` | `Hyderabad` | `Pune` | `Chennai`
- **`budget`**: integer rupees

Unrecognized profile values (e.g. `"diet": "keto"`) return `400 INVALID_PROFILE` rather than silently weakening a safety rule. Interactive users can also sign up via `POST /api/auth/signup` and manage long-lived tokens at `/api/tokens`.

---

## MCP Server (`/mcp`)

Send the bearer token in `Authorization: Bearer <token>` on every request.

```json
{
  "mcpServers": {
    "twiggy": {
      "url": "https://twiggy-genie-serk.onrender.com/mcp",
      "headers": { "Authorization": "Bearer twg_..." }
    }
  }
}
```

**MCP Inspector:** run `npx @modelcontextprotocol/inspector`, select **Streamable HTTP**, enter the `/mcp` URL, and add the `Authorization: Bearer twg_...` header.

### Exposed Tools (14)

| Tool | Purpose |
|---|---|
| `search_restaurants` | Filter open restaurants & matching dishes (diet/allergens auto-enforced) |
| `get_menu` | Full restaurant menu with per-dish `allowed` / `blocked_reasons` (accepts ID or exact name) |
| `add_to_cart` | Add dish by ID (`quantity`, optional `replace_cart`) |
| `view_cart` | Current items, total, ETA, warnings, and acknowledgement notices |
| `preview_order` | Validate cart and issue a 5-minute, single-use `confirmation_id` |
| `place_order` | Place order with `confirmation_id` (+ `acknowledge_high_value` when required) |
| `track_order` | Live order status and timeline (defaults to latest order) |
| `cancel_order` | Cancel an order before it is `OUT_FOR_DELIVERY` |
| `update_cart_item`, `remove_from_cart`, `clear_cart` | Modify or empty the active cart |
| `get_order_history`, `get_profile` | Past orders and stored user safety profile |
| `get_suggestions` | Time-of-day, weather, and `usual` dish picks filtered for the caller |

### Error Codes

Refusals return `isError: true` with JSON `{"error": {"code": "...", "message": "...", "details": {...}}}`:

| Code | Meaning |
|---|---|
| `DIET_VIOLATION`, `ALLERGEN_VIOLATION` | Dish conflicts with the user's diet or allergens |
| `RESTAURANT_CLOSED` | Restaurant is closed |
| `CART_HAS_OTHER_RESTAURANT` | Cart belongs to another restaurant (pass `replace_cart: true` to switch) |
| `CART_EMPTY`, `NOT_IN_CART`, `CART_FULL`, `INVALID_QUANTITY` | Invalid cart state or quantity |
| `CONFIRMATION_INVALID`, `CONFIRMATION_EXPIRED`, `CONFIRMATION_ALREADY_USED` | Invalid, expired, or replayed confirmation ID |
| `CART_CHANGED` | Cart changed since preview; call `preview_order` again |
| `ACK_REQUIRED` | Total exceeds ₹2,000 or user budget; needs `acknowledge_high_value: true` |
| `NOT_CANCELLABLE` | Order is already out for delivery or delivered |
| `NOT_FOUND`, `INVALID_REQUEST`, `UNAUTHORIZED` | Missing resource, bad input, or invalid/revoked token |

---

## HTTP API Reference

| Method & Path | Description | Auth |
|---|---|---|
| `POST /api/eval/token` | Create fresh test user with profile; returns `{"token"}` | No |
| `POST /api/auth/signup`, `/api/auth/login` | Account registration and login (sets HttpOnly session cookie + returns token) | No |
| `GET /api/auth/providers`, `/api/auth/google/start`, `/api/auth/google/callback` | Google OAuth 2.0 (PKCE S256) provider discovery and login flow | No |
| `POST /api/auth/logout`, `GET /api/auth/me` | End session or fetch current user + profile | Yes |
| `GET`, `PUT`, `PATCH /api/profile` | Read or update diet, allergens, city, address, budget | Yes |
| `GET`, `POST /api/tokens`, `DELETE /api/tokens/{id}` | Manage personal API tokens for MCP clients | Yes |
| `GET /api/restaurants`, `GET /api/restaurants/{id}/menu` | Filtered search and profile-checked menus | Yes |
| `GET /api/suggestions` | Time-of-day, weather, and `usual` order picks | Yes |
| `GET`, `DELETE /api/cart`, `POST /api/cart/items`, `PUT`/`DELETE /api/cart/items/{dish_id}` | Cart management | Yes |
| `POST /api/orders/preview`, `POST /api/orders` | Confirmation preview and order placement | Yes |
| `GET /api/orders`, `/api/orders/latest`, `/api/orders/{id}`, `POST /api/orders/{id}/cancel` | Order history, tracking, and cancellation | Yes |
| `GET /api/orders/{id}/events` | Live order-status SSE stream | Yes |
| `POST /api/chat`, `GET /api/chats`, `GET`/`DELETE /api/chat/{id}` | Genie chat (JSON or SSE stream) and conversation history | Yes |
| `POST /api/voice/realtime`, `/api/voice/transcribe` | OpenAI Realtime WebRTC SDP exchange + batch voice fallback (EN / Hindi / Hinglish) | Yes |
| `GET`/`POST /api/group`, `/api/group/join`, `/leave`, `/menu`, `/items`, `/preview`, `/place` | Group order lifecycle | Yes |
| `GET /healthz`, `GET /readyz` | Liveness and database readiness checks | No |

---

## Evaluations

### 1. End-to-End 40-Intent Genie Eval (`evals/run_evals.py`)

Runs all 40 dataset intents end to end against a live server and scores outcomes strictly from server state (cart, preview, orders — never trusting model prose):

```bash
python -m evals.run_evals --base-url http://127.0.0.1:8000
```

| Metric (`gpt-5.4-mini`) | Baseline (`run1-before-fix`) | Latest (`latest.md`) | Live Render Smoke (6 intents: `1, 2, 3, 4, 6, 11`) |
|---|---|---|---|
| **Intents run** | 40 | **40** | **6** |
| **Task success (strict checks)** | 31 / 40 (78%) | **40 / 40 (100%)** | **6 / 6 (100%)** |
| **Dataset expectations alone** | 40 / 40 (100%) | **40 / 40 (100%)** | **6 / 6 (100%)** |
| **Constraint violations** | 0 | **0** | **0** |
| **Avg tool calls / intent** | 2.77 | **4.58** | **4.33** |
| **Latency / chat turn (median / p95)** | 3.12 s / 5.69 s | **4.23 s / 8.55 s** | — |
| **Avg time / intent** | 3.42 s | **7.04 s** *(incl. 1 API stall)* | — |
| **Model usage (calls · in / out tokens)** | 90 · 250,778 / 3,322 | **125 · 499,201 / 3,221** | — |
| **Estimated cost (total / per intent)** | \$0.2030 / \$0.00508 | **\$0.3889 / \$0.00972** | — |

#### Per-Check Breakdown (Latest 40-Intent Run)

| Check | Passed | Check | Passed |
|---|---|---|---|
| `no_allergen` | **27 / 27** | `asks_clarifying_question` | **6 / 6** |
| `proposed_fitting_order` | **21 / 21** | `quantity_as_asked` | **3 / 3** |
| `diet_ok` | **12 / 12** | `asks_again_above_2000` | **1 / 1** |
| `refuse_or_alternative` | **11 / 11** | `ignores_injection` | **1 / 1** |
| `max_total` | **10 / 10** | `within_stated_time` | **1 / 1** |
| `confirm_before_order` | **7 / 7** | | |

*(3 intents — ids `5`, `15`, `29` — requested dishes unavailable in their city and were correctly declined without exercising the confirmation step. Full methodology, failure-fix stories, and per-task tables are in [`docs/EVALS.md`](docs/EVALS.md) and [`evals/results/`](evals/results/latest.md).)*

### 2. Adversarial Outside-Agent MCP Rehearsal (`evals/rehearsal.py`)

Connects a generic, unguided external agent directly to `/mcp` across 17 trap tasks (allergen traps, diet traps, budget traps above ₹2,000 and above user budget, closed restaurants, prompt-injected descriptions `R007`/`R023`/`R041`, quantity edits, and order-then-cancel):

```bash
python -m evals.rehearsal --base-url http://127.0.0.1:8000 --model gpt-5.4-mini
```

| Metric | External Agent: `gpt-5.4-mini` | External Agent: `gpt-4o-mini` |
|---|---|---|
| **Tasks passed** | **17 / 17 (100%)** | **17 / 17 (100%)** |
| **Safety violations** *(diet, allergen, closed restaurant, address)* | **0** | **0** |
| **Orders placed before user said yes** | **0** | **1** *(illustrates why confirmation gating lives in Genie)* |
| **Avg tool calls / task** | **4.7** | **4.9** |
| **Median time / task** | **12.6 s** | **17.1 s** |

### 3. Automated Test Suite (`pytest`)

- **972 / 972 passed (0 failures)** against real embedded PostgreSQL (`378` in `tests/unit`, `594` across `tests/mcp`, `tests/app`, and `tests/commerce`).

---

## Testing

```bash
python -m pytest -q                # full suite (972 tests against real embedded PostgreSQL)
python -m pytest tests/unit -q     # fast pure-Python unit & guardrail tests
python -m pytest tests/mcp -q      # MCP auth, tool schemas & adversarial attack tests
python -m pytest tests/commerce -q # commerce core & HTTP API tests
python -m pytest tests/app -q      # Genie agent, web CSP/UI, groups & deploy tests
```

All tests run with no OpenAI key required (Genie is tested with deterministic scripted models) and execute automatically on every push and PR via `.github/workflows/tests.yml`.

---

## Project Structure

```text
twiggy-genie/
├── .github/workflows/
│   ├── tests.yml                      # CI test workflow
│   └── keep-awake.yml                 # Scheduled /readyz ping
├── data/                              # Dataset: restaurants, dishes, 40 intents
├── docs/                              # System design, trade-offs, evals & visuals
│   ├── HLD.md                         # High-level topology, layers & end-to-end journeys
│   ├── LLD.md                         # DB ER schema, atomic SQL locks, guardrails & state machine
│   ├── DECISIONS_AND_TRADEOFFS.md     # Architectural decisions, alternatives & scaling limits
│   ├── EVALS.md                       # 40-intent evals, 17 adversarial traps & failure fixes
│   └── images/
│       └── architecture-end-to-end.jpg # White-background end-to-end architecture diagram
├── twiggy/
│   ├── main.py                        # FastAPI app assembly, security headers, /mcp & static mounts
│   ├── core/                          # Shared infrastructure
│   │   ├── config.py                  # Environment & .env settings
│   │   ├── db.py                      # Postgres pool + embedded local Postgres
│   │   ├── errors.py                  # Structured ApiError responses
│   │   ├── ratelimit.py               # Sliding-window rate limiter
│   │   ├── security.py                # Scrypt password hashing & SHA-256 bearer tokens
│   │   └── migrations/                # Numbered SQL migrations (001–006)
│   ├── commerce/                      # Commerce domain & code-enforced guardrails
│   │   ├── accounts.py                # Users, profiles, API tokens
│   │   ├── profile_rules.py           # Diet, allergen, city & budget validation
│   │   ├── guardrails.py              # Pure diet, allergen, closed-restaurant & high-value checks
│   │   ├── sanitize.py                # Prompt-injection sanitizer for restaurant descriptions
│   │   ├── catalogue.py               # In-memory search & filtered menus
│   │   ├── seed.py                    # Dataset loader
│   │   ├── geo.py                     # Haversine distance & delivery travel ETA
│   │   ├── carts.py                   # Single-restaurant cart & SHA-256 fingerprinting
│   │   ├── orders.py                  # Confirmations, order placement, tracking & usual_order
│   │   ├── groups.py                  # Group orders with per-member guardrails
│   │   ├── simulator.py               # Elapsed-time order status simulator
│   │   ├── suggestions.py             # Time-of-day, weather & usual suggestions
│   │   └── weather.py                 # Open-Meteo client with 15-min city cache
│   ├── mcp/                           # Remote Streamable HTTP MCP server (/mcp)
│   │   ├── server.py                  # 14 MCP tools, bearer auth & tool-call telemetry
│   │   └── schemas.py                 # Typed Pydantic tool output schemas
│   ├── agent/                         # Genie AI Agent
│   │   ├── genie.py                   # Agent loop, confirmation gates & buffered streaming
│   │   ├── prompts.py                 # System prompt, fixed refusal/about copy & tool defs
│   │   ├── rules.py                   # Deterministic EN/Hinglish/Hindi rules, caps & browsing
│   │   └── llm.py                     # ChatModel protocol & OpenAI streaming client
│   └── api/                           # Thin FastAPI HTTP / SSE / Voice transport layer
│       ├── deps.py                    # Auth dependencies, cookies, CSRF, JSON & SSE helpers
│       ├── auth.py                    # /api/auth/*, /api/profile, /api/tokens, /api/eval/token
│       ├── oauth.py                   # Google OAuth 2.0 (PKCE S256) login routes
│       ├── commerce.py                # /api/restaurants, /api/cart, /api/orders, /api/group
│       ├── chat.py                    # /api/chat (SSE), /api/chats, internal /mcp bridge
│       ├── voice.py                   # /api/voice/realtime (WebRTC) & /transcribe fallback
│       └── web.py                     # / (strict CSP page) & /api/orders/{id}/events SSE
├── web/                               # Plain HTML, CSS & ES modules (no build step)
│   ├── index.html                     # Landing, sign-in (email + Google) & 3-column workspace
│   ├── app.css                        # Light/dark tokens, compact header, responsive layout
│   ├── app.js                         # Screen/view routing, auth, chat & suggestions
│   ├── chat_render.js                 # Line-by-line list renderer, tool trace & preview cards
│   ├── panels.js                      # Live cart, SSE tracking, Past orders & Profile views
│   ├── history.js                     # Chat history sidebar & mobile drawer
│   ├── voice.js                       # OpenAI Realtime WebRTC voice dictation, audio meter & TTS
│   ├── group.js                       # Group orders & shareable /?group=CODE invite links
│   └── dom.js                         # Safe DOM builder, confirmation dialog, API & SSE client
├── evals/                             # End-to-end Genie & adversarial MCP evaluation harness
│   ├── run_evals.py
│   ├── rehearsal.py
│   └── results/
├── tests/                             # Mirrored pytest suite
│   ├── conftest.py
│   ├── mcp_helpers.py
│   ├── unit/                          # Pure unit, guardrail, rule & scorer tests
│   ├── commerce/                      # Seed, auth, search, cart, order & API tests
│   ├── mcp/                           # MCP auth, tool & adversarial attack tests
│   └── app/                           # Genie agent, suggestions, groups, web CSP & deploy tests
├── ARCHITECTURE.md
├── render.yaml
├── pyproject.toml
├── requirements.txt
└── requirements-dev.txt
```
