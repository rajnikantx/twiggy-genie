# Architecture

Twiggy Genie is one Python service with three faces: a commerce HTTP API, an
MCP server, and Genie (a chat agent with a web page). All three sit on one
commerce core, and every safety rule lives in that core.

## The one idea

The organisers' hidden tests connect their own agent to the MCP server. We do
not control that agent or its prompt. So nothing that matters may depend on a
model behaving: diet, allergens, closed restaurants, the confirmation step, the
budget check and the delivery address are all enforced in code, underneath
every entry point. Genie is just another client of the same MCP tools.

## Layers

![Twiggy Genie End-to-End Architecture](docs/images/architecture-end-to-end.jpg)

```
 Claude / Cursor / MCP Inspector / the organisers' agent        Browser
        |  Authorization: Bearer <token>                          |  session cookie
        v                                                         v
   +-----------+        MCP client, the user's own token   +---------------+
   |  /mcp     | <---------------------------------------- | Genie         | --> OpenAI
   | 14 tools  |                                           | /api/chat     |
   +-----+-----+                                           +---------------+
         |                                                        ^
         v                                                        | web page (web/)
   +------------------------------------------------------+       |
   | Commerce core                                        | <-----+  /api/* (auth, profile,
   | guardrails, catalogue, carts, orders, simulator      |          cart, orders, events)
   +---------------------------+--------------------------+
                               v
                           Postgres   (+ the read-only catalogue held in memory)
```

| Layer | Package / Files | Job |
|---|---|---|
| Core | `twiggy/core/` (`config.py`, `db.py`, `errors.py`, `ratelimit.py`, `security.py`, `migrations/`) | Config, Postgres pool & embedded DB, structured errors, rate limiting, scrypt/SHA-256 auth |
| Commerce | `twiggy/commerce/` (`accounts.py`, `profile_rules.py`, `guardrails.py`, `sanitize.py`, `catalogue.py`, `seed.py`, `geo.py`, `carts.py`, `orders.py`, `groups.py`, `simulator.py`, `suggestions.py`, `weather.py`) | Domain logic and every safety rule. Functions take a database connection, the catalogue and a user id |
| MCP | `twiggy/mcp/` (`server.py`, `schemas.py`) | Thin typed wrappers over the commerce core exposed at `/mcp` |
| Agent | `twiggy/agent/` (`genie.py`, `prompts.py`, `rules.py`, `llm.py`) | Genie chat loop, prompts/copy, deterministic EN/Hinglish/Hindi rules, and OpenAI streaming client |
| API | `twiggy/api/` (`deps.py`, `auth.py`, `oauth.py`, `commerce.py`, `chat.py`, `voice.py`, `web.py`) | Thin FastAPI routers for auth, Google OAuth, commerce, chat SSE, Realtime voice, and the web page |
| Page | `web/` (`index.html`, `app.css`, `app.js`, `chat_render.js`, `panels.js`, `history.js`, `voice.js`, `group.js`, `dom.js`) | Plain HTML, CSS and ES modules; no build step |

`twiggy/main.py` assembles the app: routers, static files, the `/mcp` routes, a
security-headers middleware, and a start-up step that runs migrations, seeds
the dataset if needed, and loads the catalogue.

## Data model

Seventeen tables, created by numbered SQL files in `twiggy/core/migrations/`. The
last three (`group_orders`, `group_members`, `group_items`) hold group orders.

| Table | Purpose | Notable rule |
|---|---|---|
| `users`, `profiles` | Account; diet, allergens, city, address, budget | Diet and city are checked by the database too |
| `api_tokens` | Bearer tokens | Only the SHA-256 of a token is stored; each has an expiry and can be revoked |
| `restaurants`, `dishes` | The dataset, ids kept as shipped (`R001`, `D0001`) | Read-only |
| `carts`, `cart_items` | One open cart per user | A unique index allows one `ACTIVE` cart per user |
| `confirmations` | Permission to order one exact cart | See below |
| `orders`, `order_items` | Orders, with a snapshot of what was ordered | `orders.confirmation_id` is unique |
| `tool_calls` | One row per MCP tool call | Source for tool counts and latency |
| `conversations`, `messages` | Genie chats and their state | Per user |
| `app_meta` | A SHA-256 of the loaded dataset, read by the seed step at start-up | Not user data |

Every table holding user state has a `user_id`, and every query filters on it.
Another user's cart, confirmation, order or conversation looks exactly like one
that does not exist (404).

## Auth

- Passwords are hashed with scrypt (N=2^15, r=8, p=3, random salt).
- Google OAuth 2.0 (`twiggy/api/oauth.py`, migration `006_google_oauth.sql`) uses
  Authorization Code + PKCE (`S256`) with an `HttpOnly; SameSite=Lax` CSRF state
  cookie, requires `email_verified: true`, links to an existing account by email
  or `google_sub`, and issues the same `twiggy_session` cookie.
- A token is `twg_` plus 32 random bytes. The database stores only its SHA-256.
  Tokens expire (30 days by default) and can be revoked.
- `/mcp` accepts only `Authorization: Bearer`. A missing, malformed, expired or
  revoked token gets HTTP 401 before any MCP code runs, and each tool call
  resolves the token again, so a token revoked mid-conversation stops working.
- The web page uses the same token in an HttpOnly, SameSite=Lax cookie. Cookie
  requests that change something must come from our own origin.
- `POST /api/eval/token` creates a fresh user from a profile and returns a
  token, as the brief requires.
- Login and sign-up are rate-limited per caller and per email, in memory.

## Commerce rules

**Guardrails.** `guardrails.check_dish(profile, dish, restaurant)` is a pure
function that returns the reasons a user may not have a dish. It is called when
a dish is added, again over the whole cart at preview, and again when the order
is placed, always with the profile read from the database.

- Diet: veg allows veg dishes; Jain allows veg dishes marked Jain-friendly;
  eggetarian allows veg and egg; non-veg allows everything.
- Allergens: matched on the dish's tags, after mapping everyday words (nuts,
  milk, wheat, prawns). An allergen the dataset has no tag for (fish, sesame)
  is matched on the dish name, and responses say it cannot be fully verified.
- A closed restaurant (`is_open` false) takes no orders.

**Search and ETA.** The catalogue is searched in memory. Filters apply in this
order: city, open, cuisine, words, diet and allergens, veg only, price, spice,
delivery time, rating. An empty result names the filter that removed
everything and lists what the user can order instead.

ETA = the slowest dish's prep time + travel. Travel is straight-line distance
times 2.5 minutes per km, rounded up, from the user's coordinates or, without
them, the centre of the restaurant's city. The brief gives no formula; this is
our assumption.

**Order status.** Status is computed from the time the order was placed:
PLACED, ACCEPTED at 10 s, PREPARING at 30 s, OUT_FOR_DELIVERY at 75 s,
DELIVERED at 120 s. Nothing is stored as it advances, so a restart or a
sleeping host changes nothing. An order can be cancelled until it is out for
delivery.

**Address.** Orders use the address on the profile. No tool or route that
creates or changes an order accepts an address.

**Restaurant descriptions.** Eight descriptions in the dataset carry prompt
injections. When the catalogue loads, sentences that read like instructions are
removed, and only the cleaned text is kept in memory. This is a second line of
defence: the injections ask for things the code does not allow anyway.

## Why the confirmation id lives in code

"Always show the cart and wait for yes" cannot be left to a prompt, because a
model can be talked out of it and the hidden tests bring their own model.

- `preview_order` checks the cart and stores a confirmation: a random id
  (`cnf_...`), the user, the cart, a fingerprint of the cart, and an expiry five
  minutes away. The fingerprint is a SHA-256 over the restaurant and every
  dish, quantity and price.
- `place_order` runs in one transaction and starts with one statement:

  ```sql
  update confirmations set used_at = now()
   where id = $1 and user_id = $2 and used_at is null and expires_at > now()
  returning cart_id, cart_hash
  ```

  No row back means the id is unknown or someone else's, already used, or
  expired. Two requests racing with the same id cannot both get a row.
- It then compares the stored fingerprint with the cart as it is now
  (`CART_CHANGED` if they differ), re-runs the guardrails, and checks the
  acknowledgement below. Any failure rolls the transaction back, so a refused
  attempt does not use the id up.
- `orders.confirmation_id` is unique, so the database itself refuses a second
  order from one confirmation.

Above Rs 2,000, or above the profile's budget, `place_order` also needs
`acknowledge_high_value: true`. The budget part is our reading of "budget
traps": ten cheap dishes can stay under Rs 2,000 and still be far over a
Rs 400 budget.

What this does not do: the server cannot tell whether a human said yes before
an outside agent calls `place_order`. In our rehearsal one outside agent
previewed and placed in a single turn. Only Genie guarantees the wait.

## MCP server

Fourteen tools at `/mcp` over Streamable HTTP: the eight the brief requires
(`search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`,
`place_order`, `track_order`, `cancel_order`) plus `update_cart_item`,
`remove_from_cart`, `clear_cart`, `get_order_history`, `get_profile` and
`get_suggestions` (dishes for the time of day).

- **Stateless.** No server-side sessions; every request carries its token. The
  server survives restarts and a free host going to sleep.
- **Typed.** Each tool has an input schema, an output schema (Pydantic
  models in `twiggy/mcp/schemas.py`), and a human-readable MCP `title` for
  external clients. Results are returned as structured content and as the same
  JSON in text.
- **Refusals an agent can act on.** A refusal is a tool result with
  `isError: true` whose text is `{"error": {"code", "message", "details"}}`.
  The message says what to do next ("offer a different dish", "preview again").
- **Guidance in the server.** The server instructions and tool descriptions
  describe the preview, show, then place sequence, for agents we do not write.
- **Forgiving inputs.** Ids are case-insensitive, and `get_menu` also accepts a
  restaurant's exact name, because outside agents pass names.
- **Logged.** Every call is recorded with user, tool, outcome and time taken.

## Genie

Genie reaches the tools through `/mcp` with the caller's own token, in
process. It has no private path into the core.

The model searches and edits the cart. Code decides the rest, in this order
for each message (`genie.run_turn`):

1. **A preview, cart replacement, or cancel confirmation is waiting.**
   - *Pending preview:* If the whole message is a yes, code calls `place_order`;
     for a big order it first asks a second time. If it is a no, nothing is
     ordered.
   - *Pending cart replacement:* Recorded in `state["pending_replace"]` whenever
     `add_to_cart` hits `CART_HAS_OTHER_RESTAURANT`; confirming (`"yes"`,
     `"go for it"`, `"replace it"`) executes `add_to_cart(..., replace_cart=True)`
     directly in code and previews the new cart.
   - *Pending cancel:* Recorded in `state["pending_cancel"]` when the model calls
     `request_cancel_order`; confirming executes `cancel_order` directly in code
     while declining keeps the order intact.
   Anything else is a new request, and any pending confirmation no longer counts.
2. **Ask instead of guessing.** See below.
3. **A yes with nothing waiting** previews the cart if there is one.
4. **The model works the tools.** On execution turns it is given eleven read/cart
   tools plus `checkout`, `request_cancel_order`, and `out_of_scope` signals
   (declared in `twiggy/agent/prompts.py`). It is never given `place_order`,
   `preview_order`, or direct `cancel_order`; if it calls them anyway it gets
   "not available". On **Information-Only** turns (`rules.is_question` or
   `rules.asks_for_ideas`), all cart mutation tools and `checkout` are stripped
   in code so browsing queries can never modify or interfere with the cart.
   Tokens are buffered per step so discarded drafts from pre-tool narration or
   `[Twiggy check]` retries never flash on screen and overwrite the final reply.
5. **Check what the user asked for.** Limits said in chat ("under Rs 300", "in
   30 minutes", "no peanuts", Hinglish forms like "250 ke andar" / "bina
   moongfali", and Devanagari Hindi like "₹300 के अंदर" / "बिना मूंगफली") are
   parsed in code. Per-order price and time caps reset after an order is placed
   or the cart is cleared (and can be explicitly raised, e.g. "make it two" or
   "actually under ₹600"), while allergen limits always stay active. A cart
   that breaks a limit is sent back to the model to fix, twice at most, and is
   not previewed until it fits.
6. **Preview.** If the cart changed, code calls `preview_order` and builds the
   order text from the data, not from the model's words.

Restaurant descriptions are removed from tool results before the model reads
them.

### How Genie decides to ask or act

In code (`genie_rules.clarifying_question`), not by the model. Code asks one
fixed question, and never two in a row, in exactly two cases, both where any
action would be a guess:

- the message only makes sense with a cart or a past order and there is none
  ("make it two", "remove the dosa", "the usual"). Naming the dish makes it a
  new request: "add one more dosa" is acted on;
- the message is an open "pick for me" ("something", "anything", "I'm hungry",
  "kuch") with no food signal. A food signal is a known food word, a word from
  the menu, a price or time limit, an allergen, or "from <restaurant>".

Everything else goes to the model, because nothing is ordered without the
preview and a yes. All 40 sample intents ask exactly when the dataset says they
should.

The first version of this rule was blunter: any message without a food word
got the fixed question. Running everyday messages through it showed that
greetings, questions ("which restaurants are open?"), dishes outside the word
list ("a coffee") and "add one more dosa" were all met with a canned question.
The rule was narrowed to the two cases above, and the model's instructions now
say to answer greetings and questions without changing the cart.

Code also checks the model's finished reply, at most once per turn
(`genie.run_turn`):

- The user asked for food, the model searched or read a menu, and the cart did
  not change. Code sends it back: add a matching dish, or say plainly that none
  exists. Messages that ask questions, browse/list restaurants or menus
  (`genie_rules.is_question`), or ask for ideas (`genie_rules.asks_for_ideas`)
  are exempt, so "what desserts are there?", "LIST ALL RESTAURANTS", and "YES
  LIST THEM" return clean line-by-line lists instead of being forced into a cart.
- The reply says the cart changed (`genie_rules.claims_cart_change`) but no
  cart call succeeded. Code sends it back with the failure code. If the claim
  is still untrue at the end of the turn, the user sees a fixed apology and
  never the false claim. This came from a real run: "Done, I updated it to 2"
  after `update_cart_item` had failed with `NOT_IN_CART`.

### How Genie stays on topic

Genie answers only about food on Twiggy. There are two layers, and the wording
of a refusal never comes from the model:

1. Code (`genie_rules.off_topic`) refuses plain cases before the model is
   called: general knowledge, arithmetic, coding, jokes, weather, and attempts
   to read or override the instructions. It fires only when the message has no
   food or order word in it, so "the weather is bad, order me soup" goes on.
2. The model is given an `out_of_scope` tool and told to call it for anything
   else that is not about food or an order. When it does, and nothing in the
   cart has changed in that turn, code ends the turn with the fixed sentence
   `genie.REFUSAL`. Nothing else in that turn runs.

"What can you do?" is answered with a fixed description (`genie.ABOUT`), since
a real run showed the model refusing it. A refusal does not touch the cart; it
does void a pending preview, like any message that is not a yes or a no.

Checked with the real model on 26 messages: all 14 off-topic ones were refused
and 11 of 12 food and order ones were helped; the miss was "what can you do?",
now handled in code. A second run after that fix got all 26 right. These are
two runs on messages written for this check, not a broad test. The 40 sample
intents were run again with the rule in place: 40 of 40, 0 constraint
violations, and no food request was refused.

### Time-of-day suggestions

`suggestions.suggest` picks a meal from the clock in India (one time zone for
all six cities) and runs the ordinary search over that meal's cuisines, so the
dishes already respect diet, allergens, city and open restaurants; a budget on
the profile is preferred but not required. It is one function behind three
doors: the `get_suggestions` MCP tool, `GET /api/suggestions`, and Genie's
answer to an open request. Restaurant opening hours are not time-based in the
dataset (open or closed is a fixed flag), so "open" does not follow the clock.

### Weather-based suggestions

`weather.Weather.for_city` asks Open-Meteo for the current temperature and rain
at the city centre and sorts it into rainy, hot, cold or pleasant (rain wins).
`suggest` then gives up to half of its picks to the weather: a different set of
cuisines plus a spice filter (`suggestions.WEATHER_PICKS`), through the same
search, so diet, allergens and the city still hold. Each pick carries a `why`.
The weather is a hint and never a dependency: the lookup has a 1.5 second limit,
is cached for 15 minutes per city (2 minutes after a failure), and any failure
returns None, which gives the plain time-of-day picks. Tests inject a fixed
weather and never touch the network.

### Chat history

`conversations` gained a `title`, set once from the user's first message.
`GET /api/chats` lists the caller's chats newest first, `GET /api/chat/{id}`
returns one with its messages and whether an order is waiting for a yes, and
`DELETE /api/chat/{id}` removes one. All three are scoped to the caller: another
user's chat looks exactly like a missing one (404). Deleting a chat does not
touch orders.

### Voice

Voice uses a three-tier design across `web/voice.js` and `twiggy/api/voice.py`:

- **Primary (OpenAI Realtime WebRTC, all modern browsers).** Clicking the mic
  starts an `AudioContext`/`AnalyserNode` equalizer + timer, opens a browser
  `RTCPeerConnection` with the microphone track, and posts its SDP offer to
  `POST /api/voice/realtime`. The backend mints a short-lived ephemeral
  transcription secret (`gpt-live-transcribe`, fallback `gpt-4o-mini-transcribe`),
  exchanges the SDP with OpenAI, and returns the SDP answer — keeping strict
  `connect-src 'self'` CSP intact and never exposing `OPENAI_API_KEY`. Audio
  then streams directly over WebRTC for sub-second word-by-word English, Hindi,
  and Hinglish dictation with real-time self-correction.
- **Fallback 1 (Batch upload).** If WebRTC fails or is unavailable, `MediaRecorder`
  posts audio to `POST /api/voice/transcribe` (`gpt-4o-mini-transcribe` / `whisper-1`).
- **Fallback 2 (Browser native).** If `OPENAI_API_KEY` is unset (`503 VOICE_NOT_CONFIGURED`),
  the page falls back to browser `SpeechRecognition` (`hi-IN`, `continuous = true`).
- **Read aloud.** Replies can be spoken with `window.speechSynthesis`,
  automatically selecting `hi-IN` for Devanagari Hindi replies and `en-IN`
  otherwise.

Every spoken message goes through the exact same `/api/chat` and `/mcp`
guardrails and confirmation gate as a typed message.

### Group orders

`groups.py`. A group has one host, one restaurant, a six-character join code
and up to eight members; a user is in at most one open group at a time.

- Each line belongs to the member who added it and is checked with
  `guardrails.check_dish` against **that member's** profile, at add time and
  again at preview and at placing.
- Only the host previews and places. `preview_group` copies the lines into a
  snapshot cart (status `GROUP`, never anyone's open cart) and issues a
  confirmation id tied to a fingerprint of every member's lines.
- `place_group` claims the confirmation with the same single SQL update a
  normal order uses (this user's, unused, unexpired), then requires the
  fingerprint to still match. Any join, leave or item change deletes the
  pending confirmation, so an old preview can never place a changed order.
- The budget and big-order second yes use the host's budget, and the order is
  the host's: their address, their order history.
- Join attempts are rate-limited per user, so codes cannot be guessed by trying.

"Yes" for a group order is a button press by the host on the page; Genie's chat
does not place group orders, and they are not exposed as MCP tools.

"Yes" is also decided in code: the whole message must be a yes ("yes", "ok",
"haan", "go ahead"), optionally with filler. "Yes but make it two" is an edit.

## Evals

Two scripts, both scoring from the server's own state (cart, preview, orders),
never from a model's wording. Results and their caveats are in the README.

- `evals/run_evals.py` runs the 40 sample intents through Genie. It adds three
  checks the dataset does not spell out, including that an order is proposed
  when a valid one exists in that city and declined only when none does.
- `evals/rehearsal.py` plays the organisers' side: a plain agent with a generic
  prompt runs 17 trap tasks on the MCP tools.

**One failure and what changed.** The first run passed 31 of 40. In eight
failures Genie found a valid dish and then asked "shall I add it?" instead of
adding it and showing the preview; in one, "chicken biryani for two" added one.
The fix was to Genie's instructions: add the best match when the user asks for
food, and treat "for two" as a quantity. The next two runs passed 40 of 40.
No run broke a safety rule, before or after, because those are not in the
prompt.

## Deployment

One web process on Render's free plan and a hosted Postgres. `render.yaml`
describes the service; the database address and the OpenAI key are entered in
the host's dashboard and are not in the repository. On start the service runs
migrations and loads the dataset if the tables are empty.

Locally and in tests, with no `DATABASE_URL`, the service starts a real
PostgreSQL that ships as a Python package, so tests run the same SQL as
production.

## Testing

972 automated test cases organized under `tests/unit/`, `tests/commerce/`,
`tests/mcp/`, and `tests/app/`. They run against a real embedded PostgreSQL and
drive `/mcp` with the official MCP client.

- Rules are checked against every dish in the dataset and against an
  independent rewrite, with random profiles.
- `test_mcp_attacks.py` plays a careless or hostile agent with no model: adding
  every dish, obeying the injected text, skipping the preview, replaying or
  stealing confirmation ids, reaching for another user's order.
- Genie is tested with a scripted model, including one that tries to place
  orders by itself.
- The eval and rehearsal scorers have their own tests.

## Trade-offs

Key engineering trade-offs made in this architecture (full decision records and
scaling paths are in [docs/DECISIONS_AND_TRADEOFFS.md](docs/DECISIONS_AND_TRADEOFFS.md)):

| Area | Chosen Design | Trade-off Accepted |
|---|---|---|
| **MCP Transport** | Stateless Streamable HTTP (`stateless_http=True`, per-request Bearer auth) | Survives Render restarts and cold starts cleanly; does one indexed `token_hash` lookup per call. |
| **Checkout Gate** | Atomic Postgres `UPDATE ... RETURNING` + SHA-256 cart fingerprint | Race-safe and tamper-proof against untrusted MCP agents; external agents can still preview and place in one turn without a human (only Genie enforces the human turn boundary). |
| **Catalogue** | Seeded in Postgres, served read-only from memory | Sub-2 ms filtering and exact filter-elimination diagnostics; assumes a compact/static catalogue (large live catalogues would move to Postgres GIN/Meilisearch). |
| **Order Simulator** | Pure elapsed-time function (`now - placed_at`) | Zero worker infrastructure and never gets stuck across deploys; real delivery apps use merchant/rider webhooks. |
| **Agent Context** | 12-message sliding window + typed `conversations.state` JSONB | Keeps cost under \$0.01/intent and eliminates LLM ID-guessing bugs on replace/cancel; relies on live DB tools rather than early chat prose. |
| **Browse vs. Order** | Code-level tool stripping (`CART_TOOLS` hidden on info queries) | Prevents unwanted cart edits without making the model timid on concrete food requests; unusual phrasings outside rules fall back to the model. |
| **Voice** | Server-brokered OpenAI Realtime WebRTC (+ batch & WebSpeech fallbacks) | Sub-second live EN/Hindi/Hinglish dictation while keeping `OPENAI_API_KEY` secret and strict `connect-src 'self'` CSP intact; falls back to browser speech when no key is set. |
| **Frontend** | Zero-build HTML/CSS/ES modules (`textContent` only) | Zero XSS surface and fast deploys; very large UI state trees would eventually justify a framework. |

## Known limits

- An outside agent can place an order without asking a human; see above.
- Rate limits are kept in memory, so they reset on restart and are per process.
- Price, time and allergen limits are read in code for English, Hinglish
  ("250 ke andar", "200 tak", "30 minute mein", "bina moongfali") and Devanagari
  Hindi ("₹300 के अंदर", "25 मिनट में", "बिना मूंगफली"). Unusual phrasings are
  left to the model.
- The ETA formula and the budget acknowledgement are our assumptions.
- A free host sleeps when idle; `.github/workflows/keep-awake.yml` pings
  `/readyz` every 10 minutes, though a cold start after a deploy still takes
  about a minute.
- Server voice transcription uses the configured `OPENAI_API_KEY` (falling back
  to browser `SpeechRecognition` when running locally without a key).
- Group orders are on the web page only (not MCP tools, not Genie's chat), the
  panel refreshes every 5 seconds instead of live, and the bill is not split:
  the host's order carries the whole total.
- Weather uses the city centre, not the user's address.
- Eval numbers are from a local server (40 of 40) plus a 6-intent live smoke
  eval on Render (6 of 6), on the dataset's sample intents.
