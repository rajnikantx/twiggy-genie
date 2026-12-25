# Twiggy Genie — High-Level Design (HLD)

> **Navigation:** [README](../README.md) · **HLD** · [LLD](LLD.md) · [Decisions & Trade-offs](DECISIONS_AND_TRADEOFFS.md) · [Evals](EVALS.md)

![Twiggy Genie End-to-End Architecture](images/architecture-end-to-end.jpg)

---

## 1. Core Architectural Principle

> **Zero trust in the LLM for safety or transactions.**

External AI assistants (Claude, Cursor, Cana, MCP Inspector, or automated adversarial evaluators) connect to `/mcp` with models and prompts we do not control. Therefore, **no safety invariant or transactional gate depends on a prompt**:
- Diet, allergen, closed-restaurant, delivery-address, budget/₹2,000, and single-use `confirmation_id` rules are enforced in deterministic Python and PostgreSQL transactions underneath both `/api/*` and `/mcp`.
- **Genie itself is an unprivileged client of `/mcp`:** it connects over an in-process ASGI transport using the caller's own Bearer token, so it has no private shortcut around the guardrails that bind external agents.

---

## 2. System Topology

```mermaid
flowchart LR
    subgraph Clients["Clients"]
        WEB["Genie Web App<br/>(HTML/CSS/ES Modules · Strict CSP)"]
        EXT["External MCP Clients<br/>(Claude · Cursor · Cana · Inspector)"]
    end

    subgraph App["FastAPI Service (twiggy/main.py)"]
        AUTH["Auth & OAuth Layer<br/>(Scrypt · Bearer SHA-256 · Google OAuth PKCE)"]
        AGENT["Genie Agent Loop<br/>(POST /api/chat SSE · Deterministic Rules)"]
        VOICE["Voice Gateway<br/>(POST /api/voice/realtime SDP + /transcribe)"]
        MCP["Remote MCP Server<br/>(/mcp Streamable HTTP · 14 Typed Tools)"]
        CORE["Commerce Core & Guardrails<br/>(guardrails · catalogue · carts · orders · groups · simulator)"]
    end

    subgraph Data["Persistence & External APIs"]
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

---

## 3. Layered Package Architecture

| Layer | Package | Responsibility |
|---|---|---|
| **Assembly** | `twiggy/main.py` | FastAPI lifespan (migrations, dataset seeding, catalogue load, MCP session manager), `SecurityHeaders` ASGI middleware, static files, and `/mcp` route registration. |
| **Core Infrastructure** | `twiggy/core/` | Environment settings (`config.py`), Postgres connection pool + embedded local Postgres + advisory-locked migrations (`db.py`), structured `ApiError` (`errors.py`), sliding-window rate limiter (`ratelimit.py`), scrypt + SHA-256 cryptography (`security.py`). |
| **Commerce Domain** | `twiggy/commerce/` | All business rules and safety enforcement: `guardrails.py`, `profile_rules.py`, `sanitize.py`, `catalogue.py`, `geo.py`, `carts.py`, `orders.py`, `groups.py`, `simulator.py`, `suggestions.py`, `weather.py`, `accounts.py`, `seed.py`. |
| **MCP Server** | `twiggy/mcp/` | Stateless Streamable HTTP `/mcp` server (`server.py`) exposing 14 typed Pydantic tools (`schemas.py`), human-readable tool `title`s, per-request Bearer auth, CORS, and `tool_calls` telemetry. |
| **AI Agent** | `twiggy/agent/` | Genie turn loop (`genie.py`), deterministic EN/Hinglish/Hindi rules (`rules.py`), system prompt & synthetic gate tools (`prompts.py`), OpenAI streaming client (`llm.py`). |
| **HTTP / SSE / Voice API** | `twiggy/api/` | Thin FastAPI routers: `auth.py`, `oauth.py` (Google PKCE), `commerce.py`, `chat.py` (SSE + internal `/mcp` bridge), `voice.py` (Realtime WebRTC SDP + batch fallback), `web.py` (strict CSP page + live order SSE). |
| **Frontend** | `web/` | Zero-build ES modules (`app.js`, `chat_render.js`, `panels.js`, `history.js`, `voice.js`, `group.js`, `dom.js`) using `textContent` exclusively (zero `innerHTML`, zero inline JS/CSS). |

---

## 4. End-to-End Request Journeys

### A. Ordering via Genie Web App
1. **Authentication:** User signs in via Email/Password (`POST /api/auth/login`) or one-click **Continue with Google** (`GET /api/auth/google/start` → Google PKCE callback) and receives an `HttpOnly; SameSite=Lax` session cookie (`twiggy_session`).
2. **Input (Text or Voice):** User types a message or clicks the mic — the browser negotiates a WebRTC SDP session through `POST /api/voice/realtime` and streams speech directly to OpenAI Realtime Transcription for live word-by-word English/Hindi/Hinglish text.
3. **Agent Execution (`POST /api/chat` SSE):** Genie runs deterministic pre-checks (pending confirmation, off-topic refusal, clarifying question, Information-Only vs. Execution mode), then lets the LLM call read/cart tools over `/mcp` while streaming live tool progress.
4. **Preview & Confirmation:** Whenever the cart changes, Python code verifies chat constraints, calls `preview_order`, persists `confirmation_id` in `conversations.state`, and renders an interactive Order Preview Card.
5. **Placement & Live Tracking:** Only after the user explicitly replies `"yes"` (plus a second `"yes"` above ₹2,000 or above profile budget) does code call `place_order`. The frontend opens `GET /api/orders/{id}/events` (SSE) to push order-specific lifecycle updates (`PLACED` → `DELIVERED`) into the chat and live tracker.

### B. Ordering from External MCP Clients (Claude, Cursor, Cana, MCP Inspector)
1. Client obtains a Bearer token via `POST /api/eval/token` (automated/test profile) or `/api/auth/login` / `POST /api/tokens` (real account).
2. Client connects to `https://twiggy-genie-serk.onrender.com/mcp` over **Streamable HTTP** with `Authorization: Bearer <token>`.
3. `McpEndpoint` validates the token against `api_tokens` (SHA-256 hash, non-revoked, unexpired) before any MCP protocol code executes; invalid tokens receive `HTTP 401`.
4. Every tool call executes inside a single PostgreSQL transaction scoped strictly to that token's `user_id`, logs telemetry to `tool_calls`, and returns structured JSON (or actionable `isError: true` refusals).

### C. Group Orders
1. Host creates a group order (`POST /api/group`) and shares a 6-character code or direct invite URL (`/?group=<CODE>`).
2. Friends sign in and auto-join (`POST /api/group/join`), adding dishes validated against **each member's own** diet and allergens.
3. Only the host can preview (`POST /api/group/preview`) and place (`POST /api/group/place`) the combined order via the same atomic confirmation mechanism.

---

## 5. Deployment & Runtime Infrastructure

- **Application Host:** Single FastAPI/Uvicorn web process on Render (`render.yaml`, `APP_ENV=production`, `TRUSTED_PROXY_HOPS=1`, `DB_POOL_MAX=5`).
- **Database:** Hosted PostgreSQL (Supabase/Neon) in production; automatic embedded `pixeltable-pgserver` locally and in CI when `DATABASE_URL` is unset — running the exact same SQL migrations (`001`–`006`) everywhere.
- **Keep-Awake & CI:** `.github/workflows/tests.yml` runs all **972 pytest tests** on every push/PR; `.github/workflows/keep-awake.yml` pings `/readyz` every 10 minutes to minimize Render free-tier cold starts.
- **Security Perimeter:** `SecurityHeaders` middleware enforces `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store` on `/api/*` and `/mcp`, and strict CSP (`script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'`) on `/`.

---

**Next:** Dive into database tables, atomic SQL locks, guardrails, and Genie's state machine in **[LLD.md](LLD.md)**.
