# Twiggy Genie — Engineering Decisions & Trade-offs

> **Navigation:** [README](../README.md) · [HLD](HLD.md) · [LLD](LLD.md) · **Decisions & Trade-offs** · [Evals](EVALS.md)

Every system design involves deliberate choices under real constraints (external untrusted MCP agents, free-tier cloud hosting, latency, token cost, and security). This document records the key architectural decisions made in Twiggy Genie, the alternatives evaluated, and the trade-offs accepted.

---

## Summary Matrix

| # | Area | Chosen Design | Primary Alternative | Key Reason | Accepted Trade-off |
|---|---|---|---|---|---|
| 1 | MCP Transport | Stateless Streamable HTTP (`json_response=True`) | Stateful MCP sessions | Survives Render sleep/restarts & scales horizontally | Per-call token hash DB lookup (indexed) |
| 2 | Checkout Safety | Atomic Postgres `UPDATE` + SHA-256 cart fingerprint | Prompt-only confirmation / in-memory dict | Race-safe, tamper-proof against hostile MCP clients | Outside agents can still preview+place in one turn without a human |
| 3 | Genie Architecture | Unprivileged internal `/mcp` client + code state machine | Direct Python calls into commerce core | Guarantees exact guardrail parity with external clients | Small ASGI overhead (~1–2 ms per tool call) |
| 4 | Catalogue Search | Seeded in Postgres + loaded read-only in memory | Live SQL `ILIKE` / full-text queries per turn | < 2 ms filtering + exact filter-elimination diagnostics | Assumes static/small catalogue (120 restaurants, 3,000 dishes) |
| 5 | Order Lifecycle | Pure elapsed-time simulator | Celery / Redis background worker | Zero worker infra, zero stuck orders across restarts | Real production needs merchant/rider webhook events |
| 6 | Conversation Memory | 12-message sliding window + typed `state` JSONB | Full raw history + tool JSON outputs | Keeps cost < $0.01/intent & eliminates LLM ID guessing | Early prose (> 6 turns ago) isn't in prompt (DB tools cover live state) |
| 7 | Browse vs. Order | Code-level tool stripping (`CART_TOOLS` hidden) | Prompt-only browsing rules | Prevents both unwanted cart adds AND timid ordering regressions | Unusual phrasing outside rules falls back to model |
| 8 | Voice Dictation | Server-brokered OpenAI Realtime WebRTC (+ 2 fallbacks) | Client API key or 1.4s chunk polling | Sub-second live dictation while keeping API key secret & strict CSP | Needs `OPENAI_API_KEY` for Realtime (degrades to WebSpeech) |
| 9 | Frontend Stack | Vanilla HTML/CSS/ES modules + strict CSP | React / Next.js build pipeline | Zero build step, instant deploys, zero XSS (`textContent` only) | Complex UI states would eventually benefit from a framework |
| 10 | Rate Limiting | In-memory sliding window per process | Redis distributed rate limiter | Zero extra infrastructure for single-instance deployment | Resets on restart; not shared across multiple replicas |
| 11 | Local & CI DB | Embedded PostgreSQL (`pixeltable-pgserver`) | SQLite in tests + Postgres in prod | Tests run identical PostgreSQL SQL, JSONB, and `ANY(%s)` queries | Slightly slower test startup (~2–3s) than SQLite |
| 12 | Evaluation Scoring | Deterministic server-state scoring | LLM-as-a-judge on chat text | Immune to hallucinated claims or polite guardrail violations | Requires live OpenAI key for LLM eval runs (CI uses scripted models) |

---

## Detailed Decision Records

### 1. Stateless Streamable HTTP for `/mcp`
- **Context:** MCP supports both stateful sessions (`Mcp-Session-Id`) and stateless HTTP requests. Twiggy runs on Render's free tier, which restarts on deploys and sleeps when idle.
- **Decision:** Run `streamable_http_app(stateless_http=True, json_response=True)` with `Authorization: Bearer <token>` verified on every request.
- **Why:** Clients like Claude, Cursor, Cana, and automated hidden-test harnesses never break with "expired MCP session" after a restart or cold start, and revoking a token immediately blocks the very next tool call.
- **Trade-off:** Every MCP request performs one indexed `api_tokens` lookup by `token_hash` (sub-millisecond).

### 2. Confirmation ID & Cart Fingerprint in PostgreSQL (Not Prompts)
- **Context:** Evaluators connect their own agent to `/mcp`, and any LLM can be prompt-injected or hallucinate skipping checkout confirmation.
- **Decision:** `preview_order` writes a 5-minute `cnf_...` row with `SHA-256(restaurant|items|qty|price)`. `place_order` executes a single atomic `UPDATE confirmations SET used_at = now() WHERE id = $1 AND user_id = $2 AND used_at IS NULL AND expires_at > now() RETURNING cart_id, cart_hash`, re-verifies the live cart hash and guardrails, and rolls back on any error (`ACK_REQUIRED`, `CART_CHANGED`).
- **Why:** Prevents race conditions, replay attacks, post-preview cart tampering, and cross-user confirmation theft at the database layer.
- **Trade-off:** An external MCP agent can technically call `preview_order` and immediately call `place_order` in the same turn without asking a human (observed once with `gpt-4o-mini` in our rehearsal). Only Genie guarantees the human wait-for-yes turn boundary by hiding `place_order` from the LLM entirely.

### 3. Genie Connects Through `/mcp` Instead of Calling Commerce Functions Directly
- **Context:** Genie runs in the same FastAPI process as the commerce core, so calling Python functions directly would have been slightly simpler.
- **Decision:** Genie opens an in-process ASGI MCP client to `/mcp` using the user's own Bearer/session token.
- **Why:** Guarantees 100% behavioral parity between Genie and external MCP clients, exercises `/mcp` on every single chat turn and eval, and ensures Genie can never accidentally gain a privilege an MCP client doesn't have.

### 4. Seeded in Postgres + In-Memory Read-Only Catalogue
- **Context:** Multi-turn agent loops call `search_restaurants` and `get_menu` repeatedly, and empty results must explain *which exact filter* removed all matching dishes.
- **Decision:** Seed the 120 restaurants and 3,000 dishes into Postgres on startup (verified via dataset SHA-256 in `app_meta`), sanitize restaurant descriptions once on load, and hold the read-only catalogue in memory.
- **Why:** Sub-2 ms search latency, clean step-by-step filter funnel diagnostics, and zero DB pool contention during parallel agent turns.
- **Scaling path:** For a live multi-million-dish catalogue with frequent price/stock mutations, move search to Postgres GIN/trigram indexes or Meilisearch/OpenSearch with Redis caching.

### 5. Elapsed-Time Order Simulator Instead of Background Workers
- **Context:** Orders must transition `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED` and stay testable deterministically.
- **Decision:** Compute status purely from `(now - placed_at) * SIMULATOR_SPEED`.
- **Why:** Zero Redis/Celery operational overhead, immune to server restarts or Render cold starts (an order placed 2 minutes ago is always `DELIVERED` when the host wakes up), and unit-testable at exact timestamps (`now=at(75)`).
- **Scaling path:** Real food-delivery systems persist state transitions emitted by merchant POS and delivery-partner webhooks.

### 6. Bounded 12-Message History + Typed `conversations.state` JSONB
- **Context:** Feeding full conversation history plus raw 16 KB menu/search JSONs explodes token cost and latency, while feeding text-only history caused smaller models to forget exact `dish_id`s when confirming a cart replacement (`"go for it"`).
- **Decision:** Feed only the last 12 plain user/assistant messages (`HISTORY_MESSAGES = 12`) to the LLM, while storing exact transactional IDs (`pending.confirmation_id`, `pending_replace.dish_id`, `pending_cancel.order_id`, `limits`) in `conversations.state` JSONB and executing confirmations directly in Python.
- **Why:** Keeps average cost under \$0.01/intent (\$0.0097) and achieves **0 LLM guesswork** on order placement, cart replacement, and order cancellation.

### 7. Code-Level Tool Stripping for Information-Only Mode
- **Context:** Users distinguish between *asking for information* (*"let me know if you have anything spicy under 200"*) and *ordering* (*"order spicy under 300"* or *"jain food, gluten free"*). Adding a prompt-only warning against adding while browsing caused an eval regression where `"jain food, gluten free"` stopped adding dishes (intents #9, #16, #23).
- **Decision:** Keep the base system prompt crisp for execution, and enforce browsing mode **in code** by stripping `CART_TOOLS`, `checkout`, and `request_cancel_order` whenever `rules.is_question(text)` or `rules.asks_for_ideas(text)` is true.
- **Why:** Browsing queries physically cannot touch the cart or trigger `CART_HAS_OTHER_RESTAURANT`, while concrete food requests act immediately (restoring 40/40 evals).

### 8. Server-Brokered OpenAI Realtime WebRTC for Voice
- **Context:** Chunked HTTP audio polling (~1.4s intervals) felt laggy and wasn't truly real-time, while connecting directly from the browser with a static key would expose `OPENAI_API_KEY` and violate our strict `connect-src 'self'` CSP.
- **Decision:** Browser sends its WebRTC SDP offer to `POST /api/voice/realtime`; our backend mints a short-lived ephemeral OpenAI transcription secret, exchanges SDP server-side, and returns the SDP answer.
- **Why:** Achieves ChatGPT/Claude-grade sub-second live word-by-word transcription and self-correction in English, Hindi, and Hinglish while keeping the API key secret and CSP strictly `'self'`. Gracefully falls back to `/api/voice/transcribe` and browser `SpeechRecognition`.

### 9. Zero-Build Vanilla ES Modules + Strict CSP
- **Context:** Security and rapid iteration on a single-service Render deployment.
- **Decision:** Serve plain HTML, CSS, and modular ES2022 JS from `web/` with `script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'`, zero inline JS/CSS, and zero `innerHTML` (enforced by automated tests in `tests/app/test_web.py`).
- **Why:** Eliminates DOM XSS vectors by construction, zero frontend build time on deploy, and fast page loads.

### 10. Embedded PostgreSQL in Tests & Dev (Never SQLite)
- **Context:** Many Python projects test against SQLite and deploy to Postgres, hiding SQL dialect, JSONB, partial index, and locking bugs until production.
- **Decision:** Use `pixeltable-pgserver` (real PostgreSQL binary) automatically when `DATABASE_URL` is unset.
- **Why:** Every one of the **972 automated tests** validates the exact PostgreSQL migrations, `FOR UPDATE` row locks, `ANY(%s)` batched queries, and `UNIQUE` constraints that run in production.

---

**Next:** Inspect the full evaluation methodology, metrics, and failure-fix stories in **[EVALS.md](EVALS.md)**.
