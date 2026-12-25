# Twiggy Genie

**AI-native food ordering over remote MCP (Model Context Protocol)** — a commerce backend with deterministic code-enforced safety guardrails, a stateless Streamable HTTP MCP server (`/mcp`), and **Genie**, a streaming multilingual web agent with Realtime WebRTC voice ordering.

**[Live Demo](https://twiggy-genie-serk.onrender.com)** · **`https://twiggy-genie-serk.onrender.com/mcp`** · **[HLD](docs/HLD.md)** · **[LLD](docs/LLD.md)** · **[Decisions & Trade-offs](docs/DECISIONS_AND_TRADEOFFS.md)** · **[Evals](docs/EVALS.md)** · **[Architecture](ARCHITECTURE.md)**

---

## Key Impact & Engineering Highlights

- **+22% end-to-end agent accuracy (78% → 100%, 40 / 40 intents)** with **0 constraint violations**, **4.58** avg tool calls, **4.23 s** median turn latency, and **< \$0.01 / order** (\$0.0097 / intent) while cutting LLM output tokens by **20%**.
- **0% safety violations across 17 adversarial external-agent traps** (diet, allergen, budget > ₹2,000, closed restaurants, confirmation replay/tampering, and 8 prompt-injected restaurant descriptions) — safety lives in Python + PostgreSQL, never just prompts.
- **972 / 972 automated tests passing** against real PostgreSQL in GitHub Actions CI (`378` unit/property, `325` commerce, `85` MCP/attack, `184` agent/OAuth/web CSP).
- **Sub-second real-time voice ordering** in English, Hindi, and Hinglish via server-brokered **OpenAI Realtime WebRTC** without exposing `OPENAI_API_KEY` or loosening strict `'self'` CSP.

---

## How It Works

![Twiggy Genie End-to-End Architecture](docs/images/architecture-end-to-end.jpg)

1. **Two equal entry points:** Order from the **Genie Web App** (Email/Password or Google OAuth 2.0 PKCE) or connect **any external MCP client** (Claude Code, Cursor, Cana, MCP Inspector) with a per-user Bearer token.
2. **Zero shortcuts for Genie:** Genie connects to the exact same stateless `/mcp` server using the caller's token. Deterministic Python rules gate **Information-Only vs. Execution mode** (stripping cart tools on browsing queries), clarifying questions, and **wait-for-yes confirmations** for order placement, cart replacement, and order cancellation.
3. **Code-enforced commerce guardrails:** Every add, preview, and place runs `guardrails.check_dish()` (diet, 7 allergens + Hindi/English synonyms + dish-name matching, closed restaurants, profile-locked address, sanitized descriptions) and an **atomic single-use `confirmation_id` + SHA-256 cart fingerprint** transaction in PostgreSQL.
4. **Live experience:** Elapsed-time order simulator (`PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`) with live SSE push into chat, batched order history, time-of-day + Open-Meteo weather + *"Your usual"* suggestions, and shareable group orders (`/?group=<CODE>`).

---

## Tech Stack

| Layer | Technologies |
|---|---|
| **Backend & API** | Python 3.15, FastAPI, Uvicorn, Pydantic v2, `httpx2`, Server-Sent Events (SSE) |
| **MCP Server** | Official `mcp` Python SDK (Stateless Streamable HTTP, 14 typed tools with `title` metadata) |
| **Database** | PostgreSQL (`psycopg3` + `psycopg_pool`, advisory-locked SQL migrations `001–006`, embedded `pixeltable-pgserver` for dev/CI) |
| **AI & Voice** | OpenAI API (`gpt-5.4-mini` streaming tool calling) + OpenAI Realtime WebRTC (`gpt-live-transcribe` / `gpt-4o-mini-transcribe`) |
| **Auth & Security** | Scrypt (`N=2^15, r=8, p=3`), SHA-256 hashed Bearer tokens, Google OAuth 2.0 PKCE (`S256`), `HttpOnly; SameSite=Lax` cookies, strict CSP (`'self'`, zero `innerHTML`), sliding-window rate limiting |
| **Frontend** | Zero-build HTML5, CSS3 (light/dark), modular ES2022 JS |
| **Testing & CI** | Pytest (**972 tests**), Hypothesis property tests, 40-intent LLM eval + 17-trap adversarial MCP rehearsal, GitHub Actions CI |

---

## Evaluation Results

All evals score **actual server state** (database cart, preview, and placed orders) — never trusting model prose. Full per-check and per-trap tables are in **[docs/EVALS.md](docs/EVALS.md)**.

| Benchmark | Baseline | Current | Violations | Efficiency |
|---|---:|---:|---:|---|
| **40-Intent Genie Eval** (`gpt-5.4-mini`) | 31 / 40 (78%) | **40 / 40 (100%)** | **0** | 4.58 tools · 4.23 s median · \$0.0097 / intent |
| **Adversarial MCP Rehearsal** (17 traps, unguided agent) | — | **17 / 17 (100%)** | **0** | 4.7 tools · 12.6 s median |
| **Automated Test Suite** (`pytest` on real Postgres) | — | **972 / 972 (100%)** | **0** | Runs on every push/PR in CI |

---

## Connect via MCP (Test Token Contract)

**1. Mint a fresh test user & Bearer token (`POST /api/eval/token`):**

```bash
curl -s -X POST https://twiggy-genie-serk.onrender.com/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
# -> {"token": "twg_..."}
```

*(Supports `diet`: `veg` | `jain` | `eggetarian` | `nonveg`; `city`: `Bengaluru` | `Mumbai` | `Delhi` | `Hyderabad` | `Pune` | `Chennai`; `allergens` + synonyms; `budget` in INR. Interactive users can also sign up at `/api/auth/signup` or log in via Google OAuth.)*

**2. Connect any MCP client (`Claude Code`, `Cursor`, `Cana`, `MCP Inspector`):**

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

**Exposed MCP tools (14):** `search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order` *(8 required)* + `update_cart_item`, `remove_from_cart`, `clear_cart`, `get_order_history`, `get_profile`, `get_suggestions`.

---

## Run Locally

No external Postgres setup required — leaving `DATABASE_URL` empty automatically starts an embedded PostgreSQL instance, runs migrations, and seeds all 120 restaurants and 3,000 dishes.

```bash
python -m venv .venv
source .venv/Scripts/activate        # macOS/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env                 # add OPENAI_API_KEY (and optional GOOGLE_CLIENT_ID/SECRET)
uvicorn twiggy.main:app --port 8000
```

```bash
python -m pytest -q                                                # 972 tests (no API key needed)
python -m evals.run_evals --base-url http://127.0.0.1:8000         # 40-intent end-to-end eval
python -m evals.rehearsal --base-url http://127.0.0.1:8000         # 17-trap adversarial MCP eval
```

---

## Documentation & Codebase Map

| Resource | What's Inside |
|---|---|
| **[docs/HLD.md](docs/HLD.md)** | System topology, layered packages, end-to-end request journeys & deployment perimeter |
| **[docs/LLD.md](docs/LLD.md)** | 17-table DB ER schema, atomic SQL confirmation lock, guardrails pipeline, Genie state machine, WebRTC SDP & Google PKCE flows |
| **[docs/DECISIONS_AND_TRADEOFFS.md](docs/DECISIONS_AND_TRADEOFFS.md)** | 12 architectural decisions, alternatives evaluated, trade-offs & scaling paths |
| **[docs/EVALS.md](docs/EVALS.md)** | 40-intent progression, 17 adversarial trap results, real failure-and-fix case studies & test breakdown |
| **[ARCHITECTURE.md](ARCHITECTURE.md)** | Concise architecture walkthrough |
| `twiggy/` | Layered Python app: `core/`, `commerce/`, `mcp/`, `agent/`, `api/`, `main.py` |
| `web/` & `tests/` | Zero-build strict-CSP frontend (`web/`) & mirrored pytest suite (`tests/unit`, `commerce`, `mcp`, `app`) |
