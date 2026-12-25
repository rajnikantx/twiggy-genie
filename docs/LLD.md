# Twiggy Genie — Low-Level Design (LLD)

> **Navigation:** [README](../README.md) · [HLD](HLD.md) · **LLD** · [Decisions & Trade-offs](DECISIONS_AND_TRADEOFFS.md) · [Evals](EVALS.md)

This document details the exact data models, SQL locks, guardrail algorithms, agent state machine, MCP schemas, voice SDP flow, and Google OAuth PKCE flow implemented in Twiggy Genie.

---

## 1. Database Schema & Invariants (`twiggy/core/migrations/001`–`006`)

Seventeen PostgreSQL tables created under an advisory transaction lock (`pg_advisory_xact_lock`) so concurrent startups never double-apply migrations.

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

### Key Relational & Security Invariants

| Table(s) | Enforced Invariant | Implementation |
|---|---|---|
| `users`, `profiles` | Strict diet & city domain; nullable password for eval/OAuth users; unique Google identity | `CHECK` constraints on `diet` and `city`, `(lat IS NULL) = (lng IS NULL)`, `users.google_sub TEXT UNIQUE` (`006_google_oauth.sql`), scrypt (`N=2^15, r=8, p=3`) password hashing with constant-time dummy verification on unknown emails. |
| `api_tokens` | Leaked DB never leaks live tokens; instant revocation | Stores only `SHA-256(token)` (`token_hash UNIQUE`); `resolve_token` checks `revoked_at IS NULL AND expires_at > now()` on every request. |
| `carts`, `cart_items` | One active cart per user; single restaurant per cart | Partial unique index `ON carts (user_id) WHERE status = 'ACTIVE'`; `carts.version` increments on every mutation; switching restaurants requires `replace_cart=true` (otherwise `409 CART_HAS_OTHER_RESTAURANT`). |
| `confirmations`, `orders` | Single-use, non-tamperable, race-safe order placement | `orders.confirmation_id UNIQUE` + atomic conditional `UPDATE confirmations SET used_at = now() ... RETURNING cart_id, cart_hash`. |
| `conversations`, `messages` | Bounded context + deterministic machine state | `conversations.state` JSONB stores `pending`, `pending_replace`, `pending_cancel`, `limits`, `asked`; `messages` stores `(role, content, trace)`. |
| `group_orders`, `group_members`, `group_items` | Per-member safety + host-only checkout | Each item stores `added_by_user_id` and is checked against that member's profile; any membership/item change invalidates pending group confirmations. |
| All user-owned tables | Strict multi-tenant isolation | Every query filters on `user_id`; accessing another user's cart, order, confirmation, or chat returns `404 NOT_FOUND` (no ID enumeration). |

---

## 2. Atomic Confirmation Flow (`preview_order` → `place_order`)

```mermaid
sequenceDiagram
    participant U as User
    participant G as Genie / External Agent
    participant M as /mcp + Commerce Core
    participant DB as PostgreSQL

    U->>G: Order something spicy under Rs 300
    G->>M: search_restaurants + add_to_cart(dish_id)
    M->>DB: Guardrail check (diet, allergens, open) + upsert cart_items
    G->>M: preview_order()
    M->>DB: Lock cart FOR UPDATE and compute SHA-256 cart fingerprint
    M->>DB: INSERT confirmations (id=cnf_..., ttl=300s, cart_hash)
    M-->>G: Preview + confirmation_id + requires_acknowledgement
    G-->>U: Show preview card and wait for yes
    U->>G: yes (and second yes if over Rs 2000 or budget)
    G->>M: place_order(confirmation_id, acknowledge_high_value)
    M->>DB: BEGIN transaction and claim unused unexpired confirmation_id
    Note over M,DB: Verify cart_hash == live fingerprint, re-run guardrails, check ack flag. Any failure rolls back so id stays unused.
    M->>DB: INSERT orders and order_items, mark cart ORDERED, COMMIT
    M-->>U: Order placed (ord_...) and SSE live tracker starts
```

### Cart Fingerprint & Atomic Claim (`twiggy/commerce/carts.py` & `orders.py`)
- **Cart fingerprint:** `SHA-256(f"{restaurant_id}|{sorted_items}")` where each line is `"{dish_id}x{quantity}@{unit_price}"`.
- **Atomic SQL claim:**
  ```sql
  UPDATE confirmations
     SET used_at = %s
   WHERE id = %s
     AND user_id = %s
     AND used_at IS NULL
     AND expires_at > %s
  RETURNING cart_id, cart_hash
  ```
- **Failure semantics:**
  - `0 rows returned` → `_why_not_usable()` distinguishes `404 CONFIRMATION_INVALID` (missing or belongs to another user), `409 CONFIRMATION_ALREADY_USED`, and `410 CONFIRMATION_EXPIRED`.
  - `cart_hash != live_fingerprint` → `409 CART_CHANGED` (transaction rolls back).
  - Live guardrails fail (e.g., user updated profile allergens after preview) → violation error (rolls back).
  - `total > 2000` or `total > profile.budget` without `acknowledge_high_value=True` (strict JSON boolean) → `409 ACK_REQUIRED` (rolls back so the `confirmation_id` remains unused for the user's second confirmation).

---

## 3. Code-Enforced Guardrails Pipeline (`twiggy/commerce/guardrails.py` & `sanitize.py`)

`guardrails.check_dish(profile, dish, restaurant)` is a pure function invoked at **three checkpoints** (`add_to_cart`, `preview_order`, `place_order`), always reading the caller's live profile from Postgres:

1. **Diet Enforcement:**
   - `veg` → `dish.veg_type == "veg"`
   - `jain` → `dish.veg_type == "veg" and dish.jain_friendly is True`
   - `eggetarian` → `dish.veg_type in ("veg", "egg")`
   - `nonveg` → all dishes allowed
2. **Two-Layer Allergen Enforcement:**
   - Canonicalizes user allergens across the 7 dataset tags (`gluten`, `tree_nut`, `peanut`, `soy`, `dairy`, `egg`, `shellfish`) using English, Hinglish, and Devanagari Hindi synonym maps (`nuts` → `peanut` + `tree_nut`; `milk`/`paneer`/`doodh`/`दूध` → `dairy`; `wheat`/`maida`/`गेहूं` → `gluten`; `prawns`/`झींगा` → `shellfish`; `moongfali`/`मूंगफली` → `peanut`).
   - Matches against both `dish.allergens` tags **and** dish-name keywords (catching unlabelled items like `Peanut Butter Toast`, `fish`, or `sesame`). Any unlabelled custom allergen triggers an explicit `"checked by name only"` warning.
3. **Closed-Restaurant Rule:** Refuses `409 RESTAURANT_CLOSED` whenever `restaurant.is_open is False`.
4. **High-Value & Budget Gate:** Flags `OVER_2000` (`total > 2000`) and `OVER_BUDGET` (`profile.budget` set and `total > profile.budget`).
5. **Three-Layer Prompt-Injection Defense:**
   - *Catalogue load (`sanitize.py`):* Strips instruction-like sentences from the 8 prompt-injected restaurant descriptions in the dataset when loading memory.
   - *Agent boundary (`rules.strip_descriptions`):* Drops the `description` field from every MCP tool result before the LLM reads it.
   - *Commerce core:* No tool accepts a delivery address (always read from `profiles`), and `place_order` ignores any "pre-approved" claim without a valid DB confirmation row.

---

## 4. Genie Agent Deterministic State Machine (`twiggy/agent/genie.py` & `rules.py`)

```mermaid
flowchart TD
    IN["User Message"] --> P1{"Pending Confirmation in state?<br/>(order / cart replace / cancel)"}
    P1 -->|"Yes + plain yes/no"| EXEC1["Execute directly in code<br/>(0 LLM calls: place_order / replace_cart / cancel_order)"]
    P1 -->|"No or new request"| P2{"asks_what_genie_does?<br/>or off_topic?"}
    P2 -->|"Yes"| FIX["Return fixed copy<br/>(ABOUT or REFUSAL · 0 LLM calls)"]
    P2 -->|"No"| P3{"clarifying_question?<br/>(referent w/ no cart/orders<br/>OR vague w/ no food signal)"}
    P3 -->|"Yes (and didn't ask last turn)"| ASK["Ask 1 clarifying question<br/>(+ time/weather suggestions if open)"]
    P3 -->|"No"| P4{"Info-Only Query?<br/>(is_question or asks_for_ideas)"}
    P4 -->|"Yes"| RO["Strip CART_TOOLS + checkout<br/>+ request_cancel_order in code<br/>(Read-only search + numbered list)"]
    P4 -->|"No (Execution Mode)"| FULL["Offer read/cart tools +<br/>checkout + request_cancel_order<br/>(NEVER place_order/preview_order/cancel_order)"]
    FULL --> LOOP["LLM Tool Loop (max 8 steps)<br/>Buffered token streaming +<br/>[Twiggy check] constraint/claim repair"]
    LOOP -->|"cart changed"| PREV["Code calls view_cart +<br/>cart_violations + preview_order<br/>-> Render Preview Card"]
    LOOP -->|"CART_HAS_OTHER_RESTAURANT"| PR["Save state.pending_replace<br/>Ask user before replacing"]
    LOOP -->|"request_cancel_order"| PC["Code calls track_order,<br/>save state.pending_cancel<br/>Ask user to confirm"]
```

### Key Agent Mechanics
- **Tool Gating in Code:**
  - The model is **never** offered `place_order`, `preview_order`, or direct `cancel_order`.
  - On `info_only` turns (`rules.is_question(text)` or `rules.asks_for_ideas(text)`), code strips all `CART_TOOLS`, `checkout`, and `request_cancel_order`, guaranteeing browsing questions cannot modify the cart or hit `CART_HAS_OTHER_RESTAURANT`.
- **Pending State Gates (`conversations.state` JSONB):**
  - `pending`: `{confirmation_id, requires_second_yes, second_yes_asked, reasons}` — resolved by `is_yes` / `is_no`.
  - `pending_replace`: `{dish_id, quantity}` — saved automatically on `CART_HAS_OTHER_RESTAURANT`; resolved by `is_replace_yes` (`"yes"`, `"go for it"`, `"replace it"`, `"switch"`) via `add_to_cart(..., replace_cart=True)` with **0 LLM calls**.
  - `pending_cancel`: `{order_id, summary}` — saved when model calls synthetic `request_cancel_order`; resolved by `is_cancel_yes` (`"yes"`, `"cancel it"`) vs. `is_keep_order` (`"no"`, `"keep it"`, `"dont cancel"`) with **0 LLM calls**.
- **Conversation Memory Split:** Last `12` user/assistant messages (`HISTORY_MESSAGES = 12`) are fed for natural multi-turn flow; raw tool JSONs are never re-fed; exact IDs live in `conversations.state`; live cart/orders are always read fresh from Postgres.
- **Buffered Token Streaming & Self-Check (`_retry_feedback`):** Per-step tokens are buffered so drafts discarded by a tool call or `[Twiggy check]` retry never flash and overwrite in the UI. Code verifies chat-stated price/ETA/allergen limits (`cart_violations`), prevents false cart-change claims (`claims_cart_change`), and nudges at most once if a concrete food request searched without adding.
- **Multilingual Code Rules:** Yes/no confirmations, price caps (`under 300`, `250 ke andar`, `₹300 के अंदर`), ETA caps (`in 30 min`, `30 minute mein`, `25 मिनट में`), and allergen exclusions (`no peanuts`, `bina moongfali`, `बिना मूंगफली`) are parsed deterministically in `twiggy/agent/rules.py`.

---

## 5. Catalogue Search, ETA, Order Simulator & Live SSE

- **In-Memory Search Filter Order (`twiggy/commerce/catalogue.py`):**
  `city` → `is_open` → `cuisine` → `query` tokens (plural-normalized) → profile `diet` & `allergens` → `veg_only` → `max_price` → `min_spice` / `max_spice` → `max_eta_minutes` → `min_rating` → `sort` (`rating` | `eta` | `price` | `distance`). When 0 dishes remain, the search reports the exact filter that removed everything and lists safe alternatives in `notes`.
- **ETA Formula (`twiggy/commerce/geo.py`):**
  `ETA = max(prep_minutes) + ceil(2.5 × haversine_km(user, restaurant))`, falling back to `CITY_CENTRES[city]` when user coordinates are unset.
- **Elapsed-Time Order Simulator (`twiggy/commerce/simulator.py`):**
  Pure function of `(now - placed_at) * SIMULATOR_SPEED`:
  - `0s`: `PLACED`
  - `10s`: `ACCEPTED`
  - `30s`: `PREPARING`
  - `75s`: `OUT_FOR_DELIVERY` *(cancellation disabled from here onward → `409 NOT_CANCELLABLE`)*
  - `120s`: `DELIVERED`
- **Live SSE Order Push (`twiggy/api/web.py` + `web/panels.js`):**
  `GET /api/orders/{id}/events` polls every `min(2.0, max(0.2, 2.0 / speed))` seconds, emits `event: status` on transitions (plus 15s keepalive comments), and stops on `DELIVERED`/`CANCELLED`. The UI formats each chat notification with dish(es), restaurant, and `order_id`.
- **Batched Order History (`twiggy/commerce/orders.py`):**
  `list_orders()` fetches all `order_items` for the returned orders in **one batched query** (`WHERE order_id = ANY(%s)`) instead of N+1 queries.

---

## 6. MCP Server Contract (`twiggy/mcp/server.py` & `schemas.py`)

- **Transport:** `server.streamable_http_app(streamable_http_path="/mcp", stateless_http=True, json_response=True)` wrapped in `McpEndpoint` ASGI middleware (handles CORS preflight `OPTIONS`, validates `Authorization: Bearer <token>` before MCP dispatch, and accepts `/mcp` and `/mcp/` without redirects).
- **14 Tools (with Pydantic `input_schema`, `output_schema`, `ToolAnnotations`, and human-readable `title`):**
  - *Required (8):* `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`
  - *Extended (6):* `update_cart_item`, `remove_from_cart`, `clear_cart`, `get_order_history`, `get_profile`, `get_suggestions`
- **Structured Error Shape:** Refusals return `CallToolResult(is_error=True)` with JSON `{"error": {"code": "...", "message": "...", "details": {...}}}`.
- **Telemetry:** Every call writes `(user_id, tool, ok, error_code, latency_ms)` to `tool_calls`.

---

## 7. Realtime WebRTC Voice & Google OAuth 2.0 PKCE

### Voice Transcription (`twiggy/api/voice.py` + `web/voice.js`)
1. Browser opens an `AudioContext`/`AnalyserNode` equalizer + timer, creates an `RTCPeerConnection` with the microphone track, and sends its SDP offer to `POST /api/voice/realtime`.
2. Backend mints an ephemeral OpenAI Realtime transcription secret (`gpt-live-transcribe`, fallback `gpt-4o-mini-transcribe`), exchanges the SDP with `https://api.openai.com/v1/realtime/calls` via `httpx2`, and returns the SDP answer.
3. Audio streams directly browser ↔ OpenAI over WebRTC for sub-second live word-by-word transcription and real-time self-correction — keeping `OPENAI_API_KEY` server-side and `connect-src 'self'` CSP unchanged.
4. Fallbacks: `POST /api/voice/transcribe` (batch audio upload) → browser `SpeechRecognition` (`hi-IN`). TTS read-aloud auto-selects `hi-IN` vs. `en-IN`.

### Google OAuth 2.0 PKCE (`twiggy/api/oauth.py`)
1. `GET /api/auth/providers` returns `{"google": settings.google_oauth_enabled}` so the UI shows **Continue with Google** only when credentials are configured.
2. `GET /api/auth/google/start` creates random `state` (24 bytes) + PKCE `code_verifier` (48 bytes), stores `state:verifier` in an `HttpOnly; SameSite=Lax; Secure(prod)` cookie (`twiggy_oauth_state`, TTL 10 min, path `/api/auth/google`), and redirects to Google with `code_challenge = base64url(SHA-256(verifier))` (`S256`).
3. `GET /api/auth/google/callback` verifies `state` via `hmac.compare_digest`, exchanges `code` + `verifier` via `httpx2`, requires `email_verified === True`, links/creates the account (`find_or_create_google_user` by `google_sub` then non-eval email), sets `twiggy_session`, clears `twiggy_oauth_state`, and redirects to `/`.

---

## 8. Group Orders (`twiggy/commerce/groups.py` + `web/group.js`)

- One host, one restaurant, 6-character join code, max 8 members, max 1 open group per user.
- Shareable URL `/?group=<CODE>` is captured in `sessionStorage` before sign-in and auto-joined after login/signup.
- Each line is checked with `guardrails.check_dish` against **the member who added it** (at add, preview, and place).
- `preview_group` copies all member lines into a snapshot `GROUP` cart and issues a fingerprinted `confirmation_id`; any join, leave, or item edit voids pending confirmations. Host checkout uses host budget/address and creates the order under the host.

---

**Next:** Read why these architectural choices were made and their trade-offs in **[DECISIONS_AND_TRADEOFFS.md](DECISIONS_AND_TRADEOFFS.md)**.
