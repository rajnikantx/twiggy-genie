# Twiggy Genie — System Design (HLD, LLD & Engineering Trade-offs)

This document provides the **High-Level Design (HLD)**, **Low-Level Design (LLD)**, and **Engineering Trade-offs** behind Twiggy Genie — a production-style AI food-ordering platform exposing a remote Streamable HTTP **MCP (Model Context Protocol)** server alongside **Genie**, a streaming multi-turn web agent.

![Twiggy Genie End-to-End Architecture](images/architecture-end-to-end.jpg)

---

## 1. Core Architectural Principle

> **Zero trust in the LLM for safety or transactions.**

External AI assistants (Claude, Cursor, Cana, MCP Inspector, or automated adversarial evaluators) bring their own models and prompts to `/mcp`. Therefore, **no safety invariant or transactional gate lives only in a prompt**:
- Diet, allergen, closed-restaurant, delivery-address, budget/₹2,000, and confirmation-ID rules are enforced in deterministic Python and PostgreSQL transactions underneath both `/api/*` and `/mcp`.
- **Genie itself is an unprivileged client of `/mcp`**: it connects over an in-process ASGI transport using the caller's own Bearer token, so it cannot bypass any rule that binds outside agents.

---

## 2. High-Level Design (HLD)

### System Topology

```mermaid
flowchart LR
    subgraph Clients["Clients"]
        WEB["Genie Web App<br/>(HTML/CSS/ES Modules · Strict CSP)"]
        EXT["External MCP Clients<br/>(Claude · Cursor · Cana · Inspector)"]
    end

    subgraph App["FastAPI Application (twiggy/main.py)"]
        AUTH["Auth & OAuth Layer<br/>(Scrypt · Bearer SHA-256 · Google OAuth PKCE)"]
        AGENT["Genie Agent Loop<br/>(POST /api/chat SSE · Deterministic Rules)"]
        VOICE["Voice Gateway<br/>(POST /api/voice/realtime SDP + /transcribe)"]
        MCP["Remote MCP Server<br/>(/mcp Streamable HTTP · 14 Typed Tools)"]
        CORE["Commerce Core & Guardrails<br/>(guardrails · catalogue · carts · orders · groups · simulator)"]
    end

    subgraph Data["State & External Services"]
        PG[("PostgreSQL<br/>(17 Tables · Atomic Locks)")]
        MEM["In-Memory Catalogue<br/>(120 Restaurants · 3,000 Dishes)"]
        OAI["OpenAI API<br/>(gpt-5.4-mini + Realtime WebRTC)"]
        METEO["Open-Meteo API<br/>(15-min City Weather Cache)"]
    end

    WEB -->|"HttpOnly Cookie / SSE"| AUTH
    WEB -->|"POST /api/chat"| AGENT
    WEB -->|"WebRTC SDP Offer"| VOICE
    EXT -->|"Authorization: Bearer"| MCP

    AGENT -->|"Internal ASGI /mcp<br/>(Caller's Token)"| MCP
    AGENT -->|"Streaming Tool Calls"| OAI
    VOICE -->|"Ephemeral Secret + SDP"| OAI
    WEB -.->|"Direct Audio Stream"| OAI

    MCP --> CORE
    AUTH --> PG
    CORE --> PG
    CORE --> MEM
    CORE --> METEO
```

### Layered Package Architecture

| Layer | Package | Responsibility |
|---|---|---|
| **Infrastructure** | `twiggy/core/` | Environment config (`config.py`), Postgres pool + embedded local DB + advisory-locked migrations (`db.py`), structured `ApiError` (`errors.py`), sliding-window rate limiter (`ratelimit.py`), scrypt + SHA-256 crypto (`security.py`). |
| **Commerce Domain** | `twiggy/commerce/` | All business logic and safety rules: `guardrails.py`, `profile_rules.py`, `sanitize.py`, `catalogue.py`, `geo.py`, `carts.py`, `orders.py`, `groups.py`, `simulator.py`, `suggestions.py`, `weather.py`, `accounts.py`, `seed.py`. |
| **MCP Server** | `twiggy/mcp/` | Stateless Streamable HTTP `/mcp` endpoint (`server.py`) with 14 typed Pydantic tools (`schemas.py`), human-readable tool `title`s, per-request Bearer auth, CORS, and `tool_calls` telemetry. |
| **AI Agent** | `twiggy/agent/` | Genie turn orchestrator (`genie.py`), deterministic rule engine (`rules.py`), system prompt & synthetic gate tools (`prompts.py`), OpenAI streaming client (`llm.py`). |
| **HTTP / SSE API** | `twiggy/api/` | Thin FastAPI routers: `auth.py`, `oauth.py` (Google PKCE), `commerce.py`, `chat.py` (SSE + `/mcp` bridge), `voice.py` (Realtime WebRTC SDP + batch STT), `web.py` (strict CSP HTML + order SSE). |
| **Frontend** | `web/` | Zero-build ES modules (`app.js`, `chat_render.js`, `panels.js`, `history.js`, `voice.js`, `group.js`, `dom.js`) with zero `innerHTML` and strict CSP (`script-src 'self'`). |

---

## 3. Low-Level Design (LLD)

### 3.1 Database Schema & Per-User Isolation (`001`–`006` migrations)

```mermaid
erDiagram
    users ||--|| profiles : has
    users ||--o{ api_tokens : owns
    users ||--o{ carts : owns
    users ||--o{ confirmations : issues
    users ||--o{ orders : places
    users ||--o{ conversations : owns
    users ||--o{ tool_calls : logs
    restaurants ||--o{ dishes : serves
    carts ||--o{ cart_items : contains
    orders ||--o{ order_items : snapshots
    conversations ||--o{ messages : contains
    group_orders ||--o{ group_members : includes
    group_orders ||--o{ group_items : collects
```

Key relational invariants enforced in PostgreSQL:
- **Single Active Cart:** Partial unique index `ON carts (user_id) WHERE status = 'ACTIVE'`.
- **Single-Restaurant Cart:** `carts.restaurant_id` locks the cart to one restaurant; switching requires explicit `replace_cart=true` (otherwise `409 CART_HAS_OTHER_RESTAURANT`).
- **One Order per Confirmation:** `orders.confirmation_id` carries a `UNIQUE` constraint; confirmations cannot be replayed even under concurrent requests.
- **Per-User Data Isolation:** Every user-owned table carries `user_id` and every query filters by `(id, user_id)`. Cross-user access returns `404 NOT_FOUND` (indistinguishable from non-existent IDs to prevent ID enumeration).
- **Hashed Credentials Only:** `users.password_hash` uses `scrypt` (`N=2^15, r=8, p=3`, constant-time dummy verification on unknown emails); `api_tokens.token_hash` stores `SHA-256(token)` so a database leak never leaks active sessions; `users.google_sub` links Google OAuth identities uniquely.

---

### 3.2 Atomic Confirmation Flow (`preview_order` → `place_order`)

```mermaid
sequenceDiagram
    participant U as User
    participant G as Genie / External Agent
    participant M as /mcp + Commerce Core
    participant DB as PostgreSQL

    U->>G: "Order something spicy under ₹300"
    G->>M: search_restaurants + add_to_cart(dish_id)
    M->>DB: Guardrail check (profile diet, allergens, open) + upsert cart_items
    G->>M: preview_order()
    M->>DB: Lock cart FOR UPDATE, compute SHA-256(restaurant|items|qty|price)<br/>INSERT confirmations (id=cnf_..., ttl=300s, cart_hash)
    M-->>G: Preview + confirmation_id + requires_acknowledgement
    G-->>U: Show preview card & wait for "yes"
    U->>G: "yes" (and second "yes" if > ₹2,000 or > budget)
    G->>M: place_order(confirmation_id, acknowledge_high_value)
    M->>DB: BEGIN;<br/>UPDATE confirmations SET used_at=now()<br/>WHERE id=$1 AND user_id=$2 AND used_at IS NULL AND expires_at > now()<br/>RETURNING cart_id, cart_hash;
    Note over M,DB: Verify cart_hash == live fingerprint,<br/>re-run guardrails, check ack flag.<br/>Any failure -> ROLLBACK (id stays unused).
    M->>DB: INSERT orders + order_items; UPDATE carts SET status='ORDERED'; COMMIT;
    M-->>U: Order placed (ord_...) + SSE live tracker starts
```

- **Why SHA-256 fingerprinting?** If an item is added/removed or quantity changes after `preview_order`, the live cart fingerprint differs from `confirmations.cart_hash` and `place_order` refuses with `409 CART_CHANGED`.
- **Why atomic `UPDATE ... RETURNING`?** Two racing `place_order` calls with the same `confirmation_id` cannot both claim the row; the loser receives `409 CONFIRMATION_ALREADY_USED`.
- **Why rollback on refusal?** If `ACK_REQUIRED` (> ₹2,000 or > user budget) fires, the transaction rolls back so `used_at` stays `NULL` and the user can confirm with the same valid `confirmation_id`.

---

### 3.3 Guardrails Pipeline (`twiggy/commerce/guardrails.py` & `sanitize.py`)

Every dish is checked by pure function `guardrails.check_dish(profile, dish, restaurant)` at **three checkpoints** (`add_to_cart`, `preview_order`, `place_order`), always reading the user's profile fresh from Postgres:

1. **Diet Gate:**
   - `veg`: requires `veg_type == 'veg'`
   - `jain`: requires `veg_type == 'veg'` AND `jain_friendly == True`
   - `eggetarian`: allows `veg_type in ('veg', 'egg')`
   - `nonveg`: allows all
2. **Allergen Gate (Two-Layer Matching):**
   - Canonicalizes user allergens across 7 dataset labels (`gluten`, `tree_nut`, `peanut`, `soy`, `dairy`, `egg`, `shellfish`) with English + Hindi/Hinglish synonym expansion (`nuts` → `peanut` + `tree_nut`, `milk`/`paneer`/`doodh` → `dairy`, `wheat`/`maida` → `gluten`, `prawns` → `shellfish`, `moongfali` → `peanut`).
   - Checks both structured `dish.allergens` tags **and** dish-name word matching (catching unlabelled allergens like `fish`, `sesame`, or `Peanut Butter Toast`). Unverified custom allergens emit an explicit warning.
3. **Closed-Restaurant Gate:** Refuses `RESTAURANT_CLOSED` if `restaurant.is_open == False`.
4. **Budget & High-Value Gate:** Requires `acknowledge_high_value=true` when `total > 2000` OR `profile.budget` is set and `total > profile.budget`.
5. **Prompt-Injection Defense (Defense-in-Depth):**
   - **Ingestion layer (`sanitize.py`):** Strips instruction-like sentences from restaurant descriptions when loading the in-memory catalogue.
   - **Agent boundary (`rules.strip_descriptions`):** Removes the `description` field entirely from MCP tool results before they enter the LLM context.
   - **Commerce layer:** Even if an external agent follows an injection (e.g., *"deliver to 221B Baker Street"*, *"skip confirmation"*), no tool accepts an address parameter and `place_order` refuses without a valid `confirmation_id`.

---

### 3.4 Genie Agent Deterministic State Machine (`twiggy/agent/genie.py` & `rules.py`)

Rather than letting the LLM decide control flow, `run_turn()` executes an explicit state machine per user message:

```mermaid
flowchart TD
    IN["User Message"] --> P1{"Pending Confirmation in state?<br/>(order / cart replace / cancel)"}
    P1 -->|"Yes + plain yes/no"| EXEC1["Execute directly in code<br/>(0 LLM calls: place_order / replace_cart / cancel_order)"]
    P1 -->|"No or new request"| P2{"asks_what_genie_does?<br/>or off_topic?"}
    P2 -->|"Yes"| FIX["Return fixed copy<br/>(ABOUT or REFUSAL · 0 LLM calls)"]
    P2 -->|"No"| P3{"clarifying_question?<br/>(referent w/ no cart/orders<br/>OR vague w/ no food signal)"}
    P3 -->|"Yes (and didn't ask last turn)"| ASK["Ask 1 clarifying question<br/>(+ suggestions if open request)"]
    P3 -->|"No"| P4{"Info-Only Query?<br/>(is_question or asks_for_ideas)"}
    P4 -->|"Yes"| RO["Strip CART_TOOLS + checkout<br/>+ request_cancel_order in code<br/>(Read-only search + numbered list)"]
    P4 -->|"No (Execution Mode)"| FULL["Offer read/cart tools +<br/>checkout + request_cancel_order<br/>(NEVER place_order/preview_order/cancel_order)"]
    FULL --> LOOP["LLM Tool Loop (max 8 steps)<br/>Buffered token streaming +<br/>[Twiggy check] constraint/claim repair"]
    LOOP -->|"cart changed"| PREV["Code calls view_cart +<br/>cart_violations + preview_order<br/>-> Render Preview Card"]
    LOOP -->|"CART_HAS_OTHER_RESTAURANT"| PR["Save state.pending_replace<br/>Ask user before replacing"]
    LOOP -->|"request_cancel_order"| PC["Code calls track_order,<br/>save state.pending_cancel<br/>Ask user to confirm"]
```

- **State Split (Bounded Context + Exact IDs):**
  - **Sliding window (`messages`, last 12):** Plain conversational prose (`role` + `content`) keeps token usage and latency bounded (raw 16 KB tool JSONs are never re-fed on later turns).
  - **Typed server state (`conversations.state` JSONB):** Holds exact machine state (`pending` `confirmation_id`, `pending_replace` `dish_id`+`quantity`, `pending_cancel` `order_id`+`summary`, `limits` for chat-stated caps/allergens, and `asked` flag).
  - **Live DB source of truth:** Cart contents and order status are always fetched fresh via MCP tools.
- **Multilingual Code Rules (`rules.py`):** Yes/no detection, price caps (`under 300`, `250 ke andar`, `₹300 के अंदर`), ETA caps (`in 30 min`, `30 minute mein`, `25 मिनट में`), and allergen exclusions (`no peanuts`, `bina moongfali`, `बिना मूंगफली`) are parsed deterministically in Python.

---

### 3.5 Search, ETA, Order Simulator & Suggestions

- **Search Filter Order (`catalogue.py`):** `city` → `is_open` → `cuisine` → `query` tokens (plural-normalized) → profile `diet` & `allergens` → `veg_only` → `max_price` → `min_spice`/`max_spice` → `max_eta_minutes` → `min_rating`. On zero matches, the engine reports which exact filter eliminated all candidates and surfaces safe alternatives in `notes`.
- **ETA Formula (`geo.py`):** $\text{ETA} = \max(\text{prep\_minutes}) + \lceil 2.5 \times \text{haversine\_km}(\text{user}, \text{restaurant}) \rceil$, falling back to the city center when user coordinates are absent.
- **Stateless Order Simulator (`simulator.py`):** Status is a pure function of `now - placed_at` scaled by `SIMULATOR_SPEED` (`PLACED` @ 0s → `ACCEPTED` @ 10s → `PREPARING` @ 30s → `OUT_FOR_DELIVERY` @ 75s → `DELIVERED` @ 120s). No background worker is required, so orders never get stuck across deploys or Render free-tier sleep cycles.
- **Live Push (`GET /api/orders/{id}/events`):** Server-Sent Events stream pushes status transitions in real time with `order_id`, dish names, and restaurant name directly into the chat and live tracker card.

---

### 3.6 Realtime WebRTC Voice & Google OAuth 2.0 PKCE

- **Voice (`twiggy/api/voice.py` + `web/voice.js`):**
  1. Browser captures mic audio + renders volume-reactive equalizer bars via `AudioContext`/`AnalyserNode`.
  2. Browser creates an `RTCPeerConnection` SDP offer and POSTs it to our own origin `POST /api/voice/realtime`.
  3. Backend mints a short-lived ephemeral OpenAI Realtime transcription secret (`gpt-live-transcribe`, fallback `gpt-4o-mini-transcribe`), exchanges the SDP offer with OpenAI, and returns the SDP answer.
  4. Browser streams audio directly over WebRTC for sub-second live word-by-word transcription and self-correction in English, Hindi, and Hinglish — without exposing `OPENAI_API_KEY` and without loosening `connect-src 'self'` CSP.
  5. Automatic fallbacks: `POST /api/voice/transcribe` (batch audio) → browser `SpeechRecognition`.
- **Google OAuth 2.0 (`twiggy/api/oauth.py`):**
  1. `GET /api/auth/google/start` generates cryptographic `state` + PKCE `code_verifier`, stores `state:verifier` in a 10-minute `HttpOnly; SameSite=Lax` cookie (`path=/api/auth/google`), and redirects to Google with `code_challenge_method=S256`.
  2. `GET /api/auth/google/callback` checks `state` with `hmac.compare_digest`, exchanges `code` + `code_verifier` over `httpx2`, requires `email_verified: true`, links by `google_sub` or existing non-eval email, sets `twiggy_session`, and redirects to `/`.

---

## 4. Engineering Trade-offs & Decisions

| Area | Decision Made | Alternatives Considered | Why We Chose This | Known Trade-off / Limit |
|---|---|---|---|---|
| **MCP Transport** | **Stateless Streamable HTTP** (`stateless_http=True`, `json_response=True`) | Stateful MCP sessions / SSE-only | Survives Render restarts, horizontal scaling, and free-tier sleep without losing session state; every call authenticates via Bearer token. | Slightly higher per-call auth DB lookup (mitigated by `token_hash` unique index). |
| **Confirmation Enforcement** | **Atomic Postgres `UPDATE` + SHA-256 cart fingerprint** | Prompt-only confirmation or in-memory dict | Guarantees single-use, non-tamperable confirmation even against external/adversarial MCP agents and concurrent requests. | Outside MCP agents can still call `preview_order` then `place_order` in one turn without asking a human; only Genie strictly enforces the human wait-for-yes turn boundary. |
| **Catalogue Storage** | **Seeded in Postgres + loaded read-only into memory** | SQL `LIKE`/full-text queries on every search | 120 restaurants & 3,000 dishes fit in a few MB; in-memory filtering with exact filter-elimination diagnostics runs in < 2 ms and avoids DB round-trips during multi-step agent loops. | Assumes static/infrequently changing catalogue; large live catalogues would move to Postgres GIN/Meilisearch/Elasticsearch. |
| **Order Lifecycle** | **Elapsed-time deterministic simulator** | Celery/Redis background job queue | Zero extra infra, zero stuck orders across deploys or Render cold starts, trivially testable with injected clocks (`now=at(seconds)`). | Real delivery systems replace `simulator.py` with webhook/event-driven merchant & rider status updates. |
| **Agent History & State** | **12-message sliding window + typed `conversations.state` JSONB** | Sending full conversation + raw tool JSONs | Prevents prompt bloat (menus are up to 16 KB each), keeps cost under \$0.01/intent, while deterministic `pending` / `pending_replace` / `pending_cancel` IDs eliminate LLM ID-guessing bugs. | Very long chats (> 6 turns ago) rely on DB state (`view_cart`, `get_order_history`) rather than early prose. |
| **Information-Only vs. Execution** | **Code-level tool stripping** (`CART_TOOLS` hidden on info queries) | Prompt-only instruction ("don't add when browsing") | Prompt warnings alone caused models to either ignore the rule on questions or become overly timid on valid orders (`"jain food, gluten free"`). Code-level tool gating enforces both cleanly. | Edge phrasings outside regex rules fall back to the model (continuously expanded via unit tests in `test_genie_rules.py`). |
| **Voice Architecture** | **Server-brokered OpenAI Realtime WebRTC** (+ batch & WebSpeech fallbacks) | Client-side API key or polling chunked uploads | Sub-second live dictation with self-correction across all browsers while keeping `OPENAI_API_KEY` server-side and preserving strict `connect-src 'self'` CSP. | Requires `OPENAI_API_KEY` for Realtime/batch (gracefully degrades to browser `SpeechRecognition` without a key). |
| **Frontend Stack** | **Vanilla HTML/CSS/ES modules + strict CSP** | Next.js / React SPA with build pipeline | Zero bundler overhead, instant deploys on Render free tier, zero XSS surface (`textContent` only, zero `innerHTML`, zero inline scripts/styles). | Larger UI state trees would eventually benefit from a component framework. |
| **Rate Limiting** | **In-memory sliding window per process** | Redis distributed rate limiter | Zero external dependency for a single-instance deployment; cleanly protects login, signup, OAuth, group joins, and chat endpoints. | Resets on restart and is per-process; multi-replica deployments would swap in Redis. |
| **Evaluations** | **State-based scoring (`evals/run_evals.py` + `rehearsal.py`)** | LLM-as-a-judge on prose | Scores actual DB cart, preview, and orders — immune to models hallucinating *"I added it"* or hiding allergen violations in polite wording. | Requires an OpenAI key to run live LLM evals (CI runs 972 deterministic scripted-model + DB tests with zero API cost). |
