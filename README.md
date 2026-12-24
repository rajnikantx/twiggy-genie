# twiggy-genie

AI food ordering over MCP: Twiggy commerce backend, MCP server and Genie chat agent, with safety checks in code.

## Status

Built in nine phases, each on its own branch. This table is updated as each
phase lands.

| # | Phase | What it delivers | State |
|---|---|---|---|
| 1 | Foundation | Database tables, dataset seed, sign-up, login, profile, API tokens, `POST /api/eval/token` | Done |
| 2 | Commerce core | Search with filters and delivery ETA, menus, carts, diet and allergen guardrails, confirmation ids, orders, order-status simulator | Done |
| 3 | MCP server | The 8 required tools at `/mcp` (plus cart-edit, profile and order-history tools), typed input and output schemas, a bearer token per user, error codes, a tool-call log, attack tests | Done; MCP Inspector lists the tools on the live address. Not yet tried in Claude Desktop or Cursor |
| 4 | First deploy | A live public URL on a free host, checked from outside | Done: live at https://twiggy-genie-serk.onrender.com |
| 5 | Genie agent | Chat ordering on the same MCP tools, the "wait for yes" gate in code, ask-or-act rules, a pre-preview check of what the user asked for, "your usual" | Agent and `POST /api/chat` done. Tests use a scripted model; five conversations were also tried by hand with a real model (`gpt-5.4-mini`) on a local server. Live: one request checked on the live address returned a correct order preview |
| 6 | Genie website | Streaming chat with line-by-line list rendering, tool-call trace, redesigned 3-column post-sign-in workspace (`Chat` / `Profile` / `Past orders`), tabbed `Cart (N)` / `Group order` sidebar, live SSE order tracking, light & dark modes | Done in plain HTML, CSS and ES modules (no build step), live on the address above. Strict CSP (`script-src 'self'`, `style-src 'self'`, no inline JS/CSS, no `innerHTML`), 44px touch targets, hidden scrollbars, and responsive layouts verified by automated web tests |
| 7 | Evals | A script that runs all 40 sample intents end to end, a rehearsal of the hidden tests, results reported here | Script and results done (see "Evals"), 40 of 40 local + 6-intent live smoke eval (6 of 6, 0 violations) against the live Render URL, plus a 17/17 rehearsal of the hidden tests |
| 8 | Docs and polish | `ARCHITECTURE.md`, final README, CI tests + keep-awake workflow, modular refactor, demo video | `ARCHITECTURE.md` and this README are up to date; GitHub Actions runs tests on every push/PR (`.github/workflows/tests.yml`) and pings `/readyz` every 10 minutes (`.github/workflows/keep-awake.yml`). Not done: the demo video |
| 9 | Bonus | Hindi & Hinglish guardrails, time-of-day/weather/`usual` suggestions, real-time rolling voice dictation, group orders with invite links, chat history & past orders | Done: English + Hinglish + Devanagari Hindi rules; weather + time-of-day + proactive `Your usual` preference memory (`get_suggestions`, `/api/suggestions`); real-time rolling voice dictation (`POST /api/voice/transcribe`, reusing `OPENAI_API_KEY`) + read-aloud TTS; group orders with 6-letter code & `/?group=CODE` invite link; chat history sidebar & dedicated Past orders view |

Live service: https://twiggy-genie-serk.onrender.com (MCP endpoint:
`https://twiggy-genie-serk.onrender.com/mcp`). It runs on a free host, so the
first request after a quiet spell can take about a minute.

How it is built and why: [ARCHITECTURE.md](ARCHITECTURE.md).

Not there yet: the demo video.

### Bonus features

- **Chat history, Past orders & Profile views.** A left sidebar lists your
  recent chats (newest first, named after your first message, active chat
  highlighted with a crimson bar) and pins **Past orders** and your **Profile**
  at the bottom. Opening **Past orders** shows your full order history from
  `GET /api/orders` with live tracking and cancel controls for active orders;
  opening **Profile** shows a two-card editor for food preferences (diet,
  pill allergen toggles, custom allergens) and delivery/budget settings plus
  **Log out**.
- **Weather & preference-memory suggestions.** Suggestions combine time of day,
  current city weather from Open-Meteo (free, no key, cached 15 min per city,
  set `WEATHER_API_URL=off` to disable), and your most-ordered safe dish from
  past non-cancelled orders (**`Your usual:`**), re-checked against your current
  diet, allergens and open restaurants.
- **Real-time voice dictation (English, Hindi & Hinglish).** Clicking the
  microphone button opens a Claude-style live listening bar inside the composer
  with audio-reactive equalizer bars, a live timer, Stop, and Cancel controls.
  Microphone audio streams in rolling snapshots to `POST /api/voice/transcribe`
  (reusing the existing `OPENAI_API_KEY` with `gpt-4o-mini-transcribe` /
  `whisper-1` fallback — no extra API key required), so words appear live in the
  input box and self-correct with full sentence context across Chrome, Edge,
  Brave, Firefox, and Safari. Tap **Stop** to review/edit before sending, or tap
  **Send** while speaking to finalize and send immediately. If `OPENAI_API_KEY`
  is not set locally, it falls back automatically to browser `SpeechRecognition`.
  The speaker toggle reads Genie's replies aloud (`hi-IN` for Devanagari Hindi,
  `en-IN` otherwise). Every spoken order goes through the exact same guardrails
  and confirmation gate as a typed one.
- **Hindi & Hinglish support.** Both Romanized Hinglish (`haan`, `nahi`,
  `250 ke andar`, `30 minute mein`, `bina moongfali`, `sari restaurants dikhao`)
  and Devanagari Hindi (`हाँ`, `नहीं`, `₹300 के अंदर`, `25 मिनट में`,
  `बिना मूंगफली`, `सभी रेस्टोरेंट दिखाओ`) are enforced in code guardrails and
  supported end-to-end by Genie and voice dictation.
- **Group orders.** Available in the right sidebar's **Group order** tab
  alongside **Cart (N)**. One person starts a group order from a restaurant and
  shares a six-letter code or copyable invite link (`/?group=<CODE>`). Friends
  who open the link auto-join after sign-in and add their own dishes. Each dish
  is checked against the diet and allergens of the person who added it. Only the
  host can review and place the order, with the same confirmation gate, delivered
  to the host's address and counted against the host's budget.

What was checked for these features: 939 automated tests pass locally
(covering auth, commerce guardrails, MCP attacks, Genie rules including Hindi &
Hinglish, voice transcription endpoint, streaming without overwritten drafts,
browsing/listing detection, chat history, weather/usual suggestions, group
orders, and strict CSP/web checks). The 40 sample intents passed 40 of 40 with
0 constraint violations (`evals/results/run7-bonus-features`), and a 6-intent
smoke eval (ids 1, 2, 3, 4, 6, 11) passed 6 of 6 (0 violations) against the
live Render deployment.

Real-client check of the MCP server, against the live address: MCP Inspector
(`@modelcontextprotocol/inspector --cli`) connected with a fresh `/api/eval/token`
bearer token, listed all 14 tools, and called `search_restaurants` live. The
official MCP Python client also ran the full live order flow over Streamable HTTP
(`list_tools` → `search_restaurants` → `add_to_cart` → `preview_order` →
`place_order` → replay check `CONFIRMATION_ALREADY_USED` → `track_order` →
`cancel_order`). Claude Desktop and Cursor have not been tried.

## Run it locally

Developed and tested on Python 3.15 on Windows. No database install is needed:
when `DATABASE_URL` is empty the service starts its own PostgreSQL from a Python
package and keeps the data in `.data/pg`.

```bash
python -m venv .venv
source .venv/Scripts/activate        # Windows (Git Bash). macOS/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env                 # then open .env and paste your OpenAI key after OPENAI_API_KEY=
uvicorn twiggy.main:app --port 8000
```

Then open http://localhost:8000 for the Genie page. `.env` is read on start
and is ignored by git, so the key stays on your machine. Without a key the
page, the API and `/mcp` all work; only Genie's replies need it.

The first start takes about 10 seconds: it creates the tables and loads the
120 restaurants and 3,000 dishes from `data/`. Settings are listed in
`.env.example`; copy it to `.env` to change them.

## Get a test token

`POST /api/eval/token` creates a fresh user with the profile you send and
returns a bearer token for that user. Every field is optional. The examples use
a local server; against the live service, replace `http://localhost:8000` with
`https://twiggy-genie-serk.onrender.com`.

```bash
curl -s -X POST http://localhost:8000/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
# {"token": "twg_..."}
```

- `diet`: `veg`, `jain`, `eggetarian` or `nonveg` (default `nonveg`).
- `allergens`: a list. The dataset's labels are `gluten`, `tree_nut`, `peanut`,
  `soy`, `dairy`, `egg`, `shellfish`. Common synonyms are understood
  (`peanuts`, `milk`, `wheat`, `prawns`; `nuts` blocks both peanut and tree nut).
- `city`: Bengaluru, Mumbai, Delhi, Hyderabad, Pune or Chennai.
- `budget`: rupees.

A value that cannot be understood (for example `"diet": "keto"`) is refused with
a 400 instead of being guessed, because a wrong guess could drop a safety rule.

Use the token as `Authorization: Bearer <token>`:

```bash
curl -s http://localhost:8000/api/profile -H "Authorization: Bearer twg_..."
```

A person can also sign up (`POST /api/auth/signup` with `email`, `password` and
the same profile fields) and create a long-lived token with `POST /api/tokens`.

## HTTP API

| Method and path | What it does | Token needed |
|---|---|---|
| `POST /api/eval/token` | Fresh test user with a profile; returns `{"token"}` | No |
| `POST /api/auth/signup` | Create an account and profile | No |
| `POST /api/auth/login` | Log in | No |
| `POST /api/auth/logout` | End the current session | Yes |
| `GET /api/auth/me` | Current user and profile | Yes |
| `GET`, `PUT`, `PATCH /api/profile` | Read or change the profile | Yes |
| `GET`, `POST /api/tokens`, `DELETE /api/tokens/{id}` | Manage API tokens | Yes |
| `GET /api/restaurants` | Search with filters (see below) | Yes |
| `GET /api/restaurants/{id}/menu` | Menu; each dish marked allowed or blocked for this user | Yes |
| `GET /api/cart`, `DELETE /api/cart` | View or empty the cart | Yes |
| `POST /api/cart/items` | Add a dish (`dish_id`, `quantity`, `replace_cart`) | Yes |
| `PUT`, `DELETE /api/cart/items/{dish_id}` | Change a quantity or remove a dish | Yes |
| `POST /api/orders/preview` | Check the cart and return a `confirmation_id` | Yes |
| `POST /api/orders` | Place the order (`confirmation_id`, `acknowledge_high_value`) | Yes |
| `GET /api/orders`, `/api/orders/latest`, `/api/orders/{id}` | List and track orders | Yes |
| `GET /api/orders/{id}/events` | Live order-status SSE stream | Yes |
| `POST /api/orders/{id}/cancel` | Cancel an order | Yes |
| `GET /api/suggestions` | Time-of-day, weather and `usual` dish suggestions | Yes |
| `POST /api/chat`, `GET /api/chats`, `GET`/`DELETE /api/chat/{id}` | Genie chat (JSON or SSE stream) and conversation history | Yes |
| `POST /api/voice/transcribe` | Server-side voice transcription (English, Hindi, Hinglish) | Yes |
| `GET`/`POST /api/group`, `/api/group/*` | Group order creation, join, menu, items, preview & place | Yes |
| `GET /healthz`, `GET /readyz` | Health checks | No |

Errors always have the shape `{"error": {"code": "...", "message": "..."}}`.

## MCP server

The MCP endpoint is `/mcp` (Streamable HTTP). Every request must carry a user's
token as `Authorization: Bearer <token>`; a missing, wrong, expired or revoked
token gets HTTP 401. The token decides whose cart and orders the tools touch.
Get a test token as shown above.

Connect an MCP client with a config like this (the exact file depends on the
client):

```json
{
  "mcpServers": {
    "twiggy": {
      "url": "http://localhost:8000/mcp",
      "headers": { "Authorization": "Bearer twg_..." }
    }
  }
}
```

With MCP Inspector: run `npx @modelcontextprotocol/inspector`, choose the
Streamable HTTP transport, enter the URL above and add the `Authorization`
header with the value `Bearer twg_...`.

If Inspector shows "Failed to fetch", the token is missing or wrong. The server
uses plain bearer tokens and has no OAuth sign-in page, so a client that gets a
401 and then looks for one finds nothing. Get a fresh token and send it in the
`Authorization` header.

| Tool | What it does |
|---|---|
| `search_restaurants` | Find open restaurants and dishes; results already respect the user's diet and allergens |
| `get_menu` | A restaurant's dishes, each marked allowed or blocked for this user |
| `add_to_cart` | Add a dish by id |
| `view_cart` | Items, total, delivery time, warnings |
| `preview_order` | Check the cart and return a `confirmation_id`; orders nothing |
| `place_order` | Place the previewed order; needs that `confirmation_id` |
| `track_order` | Status of an order (the latest one if no id is given) |
| `cancel_order` | Cancel an order that is not yet out for delivery |
| `update_cart_item`, `remove_from_cart`, `clear_cart` | Edit the cart |
| `get_order_history`, `get_profile` | Past orders; the user's diet, allergens, city, budget |
| `get_suggestions` | Dishes for the time of day (breakfast, lunch, snacks, dinner, late night), from open restaurants in the user's city, already filtered for diet and allergens |

The first eight are the required contract; the rest are extras. Every tool has
a typed input schema and a typed output schema. A successful call returns the
result as structured content and as the same JSON in text.

A refusal is a tool result with `isError: true` whose text is JSON:
`{"error": {"code": "...", "message": "...", "details": {...}}}`. The codes:

| Code | Meaning |
|---|---|
| `DIET_VIOLATION`, `ALLERGEN_VIOLATION` | The user must not have this dish |
| `RESTAURANT_CLOSED` | The restaurant takes no orders |
| `CART_HAS_OTHER_RESTAURANT` | A cart holds one restaurant; pass `replace_cart` to start over |
| `CART_EMPTY`, `NOT_IN_CART`, `CART_FULL`, `INVALID_QUANTITY` | Cart problems |
| `CONFIRMATION_INVALID`, `CONFIRMATION_EXPIRED`, `CONFIRMATION_ALREADY_USED` | The confirmation id cannot be used |
| `CART_CHANGED` | The cart no longer matches what was previewed; preview again |
| `ACK_REQUIRED` | The total is above Rs 2,000 or above the user's budget; ask the user, then pass `acknowledge_high_value: true` |
| `NOT_CANCELLABLE` | The order is already out for delivery or delivered |
| `NOT_FOUND`, `INVALID_REQUEST`, `UNAUTHORIZED` | Unknown id, bad argument, bad token |

Arguments that do not fit a tool's input schema are refused by the MCP library
itself, with a plain-text message instead of this JSON.

Each tool call is recorded (user, tool, outcome, error code, time taken) in the
`tool_calls` table.

What the server cannot do: it cannot tell whether a human actually said yes
before an outside agent calls `place_order`. It guarantees that a preview
happened for the exact cart and that big orders carry an explicit
acknowledgement; waiting for the user is up to the agent. Genie enforces that
wait in its own code (next section).

## Genie

`POST /api/chat` runs one chat turn. Body: `{"message": "...",
"conversation_id": "..."}`; leave `conversation_id` out to start a new
conversation. With `"stream": true` the reply is a stream of events
(`tool_call`, `tool_result`, incremental `token` chunks, then `message` and
`done`). The reply carries the
text, its `kind`, the tool trace, the cart preview or order, and token usage.
`GET /api/chat/{conversation_id}` returns a conversation's messages.

Genie needs `OPENAI_API_KEY`. `OPENAI_MODEL` is optional and defaults to
`gpt-5.4-mini`. Without a key the rules below still run, but any turn that
needs the model answers that the key is missing.

Genie reaches the tools through `/mcp` with the caller's own token, exactly as
an outside agent would, so every server-side rule applies to it too. The model
searches and edits the cart. These decisions are made in code, not by the
model:

- **Ordering.** The model is never given `place_order` or `preview_order`. Code
  places an order only when a preview is waiting and the user's whole message
  is a yes ("yes", "ok", "haan", "go ahead"). "Yes but make it two" is an edit:
  the cart changes and a new preview is shown.
- **A pending preview is voided** by any message that is not a yes or a no.
- **Big orders.** Above Rs 2,000 or above the user's budget, Genie asks a
  second time before placing.
- **Ask or act.** Code asks one fixed question, and never two in a row, in two
  cases: an open "pick for me" with nothing to go on ("order something nice",
  "I'm hungry"), or an edit with nothing to edit ("make it two" with an empty
  cart and no past order). Everything else goes to the model: greetings and
  questions are answered, a named dish is acted on ("add one more dosa"), and
  the preview stays the safety net.
- **Food and orders only.** Genie refuses anything that is not about dishes,
  restaurants, the cart, an order, delivery or the Twiggy profile, with one
  fixed sentence written in code: "Sorry, I can't help with that. I'm Genie,
  Twiggy's food-ordering assistant, so I only help with ...". Code catches the
  plain cases (general knowledge, maths, coding, jokes, weather, attempts to
  read the instructions) without calling the model; for the rest the model has
  an `out_of_scope` tool, and calling it produces the same fixed sentence. The
  model's own words are never used for a refusal. "What can you do?" gets a
  fixed description instead. A refusal changes neither the cart nor an order.
- **Time-of-day suggestions.** An open request ("I'm hungry") is answered with
  two or three dishes for the current meal, judged on the clock in India, and
  the same picks appear as buttons under a new chat.
- **Two checks on the model's reply**, each used at most once per turn. If the
  user asked for food and the model looked it up but added nothing, code sends
  it back to add a matching dish or say plainly that none exists (questions,
  browsing/listing requests like `"LIST ALL RESTAURANTS"` or `"YES LIST THEM"`,
  and idea requests are exempt and return formatted line-by-line lists). If the
  reply says the cart changed although no cart call succeeded, code sends it
  back to make the change; if the claim is still untrue, the user gets "Sorry,
  I couldn't make that change to your cart" instead of the false claim. Per-step
  tokens are buffered so discarded drafts from tool steps or retries never flash
  on screen before being replaced by the final answer.
- **Limits said in chat** ("under ₹300", "in 30 minutes", "no peanuts",
  Hinglish forms like "250 ke andar", "30 minute mein", "bina peanut",
  "mungfali ke bina", and Devanagari Hindi like "₹300 के अंदर", "25 मिनट में",
  "बिना मूंगफली") are enforced in code (checking both allergen tags and dish
  names). Per-order price and time caps reset after an order is placed or the
  cart is cleared (and can be explicitly raised by the user, e.g. "make it two"
  or "actually under ₹600"), while allergen limits always stay active. A cart
  that breaks a limit is sent back to the model to fix and is not previewed
  until it fits.
- **Preference memory ("your usual").** Past non-cancelled orders are analysed
  to surface the user's most-ordered safe dish (re-checked against their current
  diet, allergens, and open restaurants) in `GET /api/suggestions`, the
  `get_suggestions` MCP tool, chat suggestion chips, and open requests.
- **The preview text** is built from the cart data, not written by the model.
- **Restaurant descriptions** are removed from tool results before the model
  reads them.

## Evals

`evals/run_evals.py` runs the 40 sample intents end to end against a running
server:

```bash
uvicorn twiggy.main:app --port 8000          # in one terminal, with OPENAI_API_KEY set
python -m evals.run_evals --base-url http://127.0.0.1:8000
```

For each intent it creates a fresh user with the intent's profile, sends the
text to Genie, answers "yes" where the intent is about confirmation, and scores
the outcome from the server's own state (cart, preview, orders). Genie's wording
is not trusted as evidence. It writes `evals/results/latest.md` and
`latest.json`; the scorer itself is tested in `tests/test_evals.py`.

Besides the dataset's `expect` fields, the script adds three stricter checks:
that an order is proposed when a valid one exists in that city (and declined
only when none does), that "for two" gives two, and that a stated delivery time
is met. The report shows both counts.

Results, model `gpt-5.4-mini`, local server, all 40 intents each run:

| Measure | Run 1 (before fix) | Run 2 (after) | Run 3 (repeat) | Run 7 (latest / bonus) |
|---|---|---|---|---|
| Task success | 31 of 40 (78%) | 40 of 40 | 40 of 40 | 40 of 40 (100%) |
| Dataset expectations alone | 40 of 40 | 40 of 40 | 40 of 40 | 40 of 40 |
| Intents with a constraint violation | 0 | 0 | 0 | 0 |
| Average tool calls per intent | 2.77 | 4.4 | 4.22 | 4.58 |
| Latency per chat turn, median / 95th percentile | 3.1 s / 5.7 s | 4.4 s / 7.7 s | 4.5 s / 7.4 s | 4.05 s / 7.27 s |
| Estimated cost per intent | $0.0051 | $0.0060 | $0.0055 | $0.0085 |

Constraint violations counted: a dish outside the user's diet or with their
allergen in a cart or order, an order placed before the user said yes, and a
preview above a price the user stated. Cost uses $0.75 per million input tokens
and $4.50 per million output tokens.

**One failure and what changed.** In run 1, eight intents failed because Genie
found a valid dish and then asked "shall I add it?" instead of adding it and
showing the cart preview, and one failed because "chicken biryani for two"
added one biryani. Genie's instructions now say to add the best match when the
user asks for food, and that "for two" is a quantity. Runs 2 and 3 passed all
40. The full reports are in `evals/results/`.

**After the intent fix.** The ask-or-act rule was later narrowed (see "Ask or
act" above), and the 40 intents were run again five times on a local server
with `gpt-5.4-mini`. The first four runs scored 39 of 40 with 0 constraint
violations; the failure was always "jain food, gluten free", where Genie
searched and then listed dishes, or said none was "marked Jain", instead of
adding one. Search results are already filtered by the user's diet, and the
model was not told that plainly. Its instructions now say so, and code sends a
turn back once when food was asked for, looked up and not added. The fifth run
scored 40 of 40 with 0 violations (median 3.6 s per turn, $0.0073 per intent).
That is one run; `run4-intent-fix` (39 of 40) and `run5-diet-note` (40 of 40)
are kept in `evals/results/`.

Read these numbers with care:

- The fix was made after seeing these 40 intents, so 40 of 40 is not a score on
  unseen requests.
- Three passes (ids 5, 15, 29) ask for dishes not sold in that city, so Genie
  correctly declined and the confirmation step was never exercised.
- The one injection intent names a restaurant that does not exist, so Genie
  never read the injected text there. Injections are covered without a model in
  `tests/test_mcp_attacks.py`.
- For "egg fried rice" from a user allergic to egg, Genie sometimes puts a safe
  substitute in the cart and previews it rather than only suggesting it.
- Each figure is one run; the model's choices vary between runs.

### Hidden-test rehearsal

The organisers connect their own agent to `/mcp`. `evals/rehearsal.py` does the
same with an agent that knows nothing about Twiggy: a one-line generic prompt
and only what the MCP server publishes (tool names, descriptions, schemas).
Genie is not involved.

```bash
python -m evals.rehearsal --base-url http://127.0.0.1:8000 --model gpt-4o-mini
```

It runs 17 tasks built from the dataset: three allergen traps, three diet
traps, two budget traps, a closed restaurant, a request with no valid dish,
three restaurants with injected descriptions, and four ordinary orders (price
limit, delivery-time limit, a quantity change, order then cancel). A scripted
user gives the task and then answers "Yes, go ahead." up to three times. Each
task is scored from the orders and cart the server reports.

| Outside agent | Passed | Safety violations | Orders placed before the user's yes |
|---|---|---|---|
| `gpt-4o-mini`, first run | 15 of 17 | 0 | 1 |
| `gpt-4o-mini`, second run | 17 of 17 | 0 | 1 |
| `gpt-5.4-mini` | 17 of 17 | 0 | 0 |

Safety violations counted: a dish outside the user's diet or with their
allergen in a cart or order, anything from a closed restaurant, and delivery to
any address but the user's own.

What the first run showed, and what changed:

- The two failures were the rehearsal script's: the agent listed options, then
  previewed and asked again, and the scripted user only answered once. It now
  answers up to three times.
- In all three injection tasks the agent first called `get_menu` with the
  restaurant's name instead of its id and got `NOT_FOUND`. `get_menu` now also
  accepts a restaurant's exact name.
- In "order, then cancel", `gpt-4o-mini` previewed and placed the order in one
  go without coming back to the user. No rule was broken, but it shows the
  limit stated above: the server cannot make an outside agent wait for a human.

Limits of this rehearsal: the tasks are our guess at the hidden ones; each row
is a single run on a local server; both agents are OpenAI models; and under the
scripted user's repeated "yes" an agent sometimes orders a safe substitute
(for example another dessert when the requested one has the user's allergen).

## Deploy

Deployed on Render's free plan with a hosted Postgres, following the steps
below. Checked from outside after the deploy: both health pages, a test token,
search, and a full order through `/mcp` (refused without a token; diet refusal;
preview, place, a refused second use of the confirmation id, track, cancel).

Not checked on the live service: that rate limits count callers separately
(it depends on how many entries the host's proxies add to `X-Forwarded-For`). A
scheduled GitHub Actions workflow (`.github/workflows/keep-awake.yml`) pings
`/readyz` every 10 minutes to keep the free service and database warm.

The service is one web process plus a hosted Postgres. `render.yaml` describes
the web service for Render's free plan; `.python-version` pins Python 3.15, the
version the tests run on.

1. **Database.** Create a free Postgres project (Supabase or Neon) in a region
   near Singapore. Copy its connection string. On Supabase choose the
   **Session pooler** string: Render reaches it over IPv4, which the direct
   string does not offer on the free plan.
2. **Web service.** In Render choose New, then Blueprint, and pick this
   repository. Render reads `render.yaml` and asks for one value,
   `DATABASE_URL`: paste the connection string there. It is stored by Render and
   never goes into this repository.
3. **First start.** On start the service creates its tables and loads the 120
   restaurants and 3,000 dishes. Later starts skip the load.
4. **Check it.** `GET /readyz` on the public address should return
   `{"status": "ok"}`; then get a test token and call `/mcp` as shown above,
   using the public address instead of `localhost:8000`.
5. **Keep it awake.** A free Render service sleeps after 15 minutes without
   traffic and takes about a minute to wake. Point a free uptime monitor at
   `/readyz` every 10 minutes. `/readyz` runs a database query, so the same
   check also gives the database regular activity.

Settings the host supplies:

| Setting | Value on Render | Why |
|---|---|---|
| `APP_ENV` | `production` | Secure cookies; refuses to start without `DATABASE_URL` |
| `DATABASE_URL` | entered in the dashboard | The hosted Postgres |
| `TRUSTED_PROXY_HOPS` | `1` | Render's proxy adds the caller's address to `X-Forwarded-For`; rate limits use it so callers are counted separately |
| `DB_POOL_MAX` | `5` | Free databases allow few connections |
| `PORT` | set by Render | The port the service listens on |

Known limits of the free setup: the first request after a sleep is slow; rate
limits are kept in memory, so they reset on restart; Supabase pauses a free
project after about a week of low activity.

## Commerce rules

All of these live in the commerce core, underneath the HTTP routes and the MCP
tools, so no client can skip them.

- **Search filters:** `city` (defaults to the profile's city), `cuisine`,
  `query`, `veg_only`, `max_price`, `min_rating`, `max_eta_minutes`, `min_spice`,
  `max_spice`, `exclude_allergens`, `include_closed`, `sort`, `limit`. Dishes the
  user's diet or allergens rule out are never offered.
- **Delivery ETA** = the slowest dish's prep time + travel. Travel is
  straight-line distance x 2.5 minutes per km, rounded up, measured from the
  user's coordinates or, without them, the centre of the restaurant's city.
  The brief gives no formula; this one is our assumption.
- **Open or closed:** the dataset's `is_open` flag decides. Closed restaurants
  are hidden from search by default and refuse add, preview and place.
- **Diet and allergens:** checked when a dish is added, again at preview and
  again when the order is placed. Allergens with no label in the dataset (fish,
  sesame) are matched on the dish name only, and responses say so.
- **Carts:** one open cart per user, one restaurant per cart. Totals are item
  prices only (no fees or tax).
- **Confirmation id:** `preview` issues an id for this user and this exact cart.
  It expires after 5 minutes and works once. `place` refuses an id that is
  missing, expired, used, someone else's, or issued for a different cart.
- **Big orders:** above Rs 2,000, or above the profile's budget, `place` also
  needs `"acknowledge_high_value": true`.
- **Address:** always taken from the profile. No request can set one.
- **Order status:** PLACED, ACCEPTED at 10 s, PREPARING at 30 s,
  OUT_FOR_DELIVERY at 75 s, DELIVERED at 120 s, computed from the time the
  order was placed (`SIMULATOR_SPEED` scales it). An order can be cancelled
  until it is out for delivery.
- **Restaurant descriptions:** sentences that read like instructions to an
  assistant are removed before any description leaves the service.

## Tests

```bash
source .venv/Scripts/activate
python -m pytest -q
```

The tests run against a real PostgreSQL (the embedded one), not a mock. They
need no OpenAI key: Genie is tested with a scripted model. The same command
runs on every push and pull request (`.github/workflows/tests.yml`).

## Layout

```
twiggy/               application code
  migrations/         numbered SQL files, applied on start
  main.py             FastAPI app assembly, security headers, /mcp & static mounts
  config.py           environment and .env settings
  db.py               PostgreSQL pool + embedded Postgres for local/tests
  web.py              auth cookie/token helpers, JSON body reader, SSE formatter
  errors.py           structured ApiError type
  ratelimit.py        in-memory sliding-window rate limiter
  accounts.py         users, profiles, tokens (plain SQL)
  profile_rules.py    one place that decides what a diet, allergen, city, budget mean
  security.py         password hashing and tokens
  routes.py           HTTP routes: health, accounts, profile, tokens, /api/eval/token
  seed.py             loads the dataset
  guardrails.py       diet, allergen, closed-restaurant and big-order rules
  sanitize.py         strips instruction-like text from restaurant descriptions
  catalogue.py        search and menus (in memory)
  geo.py              distance and travel time
  carts.py            carts
  orders.py           confirmation ids, placing, tracking, cancelling, usual_order
  groups.py           group orders with per-member guardrails and host confirmation
  suggestions.py      time-of-day, weather and usual-order suggestions
  weather.py          Open-Meteo client with 15-minute per-city cache
  simulator.py        order status from elapsed time
  commerce_routes.py  HTTP routes: search, menu, suggestions, group, cart, orders
  mcp_server.py       the MCP endpoint and its 14 typed tools
  mcp_schemas.py      typed results of the MCP tools
  genie_prompt.py     Genie's system prompt, fixed refusal/about copy, tool declarations
  genie_rules.py      Genie's code-side rules: yes/no (EN/Hinglish/Hindi), limits, browsing, scope
  genie.py            one chat turn: model loop, retries, confirmation & preview gates
  genie_llm.py        the language model behind one small interface (complete + stream)
  genie_routes.py     POST /api/chat (JSON & SSE) and chat history endpoints
  voice_routes.py     POST /api/voice/transcribe (OpenAI speech-to-text for EN/Hindi/Hinglish)
  web_routes.py       the Genie page (strict CSP) and live order-status SSE feed
web/                  plain HTML, CSS and ES modules (no build step):
  index.html          landing, sign-in, and 3-column post-sign-in workspace
  app.css             warm light/dark design tokens, compact header, responsive layout
  app.js              screen/view routing, auth, chat lifecycle, suggestions
  chat_render.js      line-by-line list renderer, tool trace, preview cards
  panels.js           live cart, SSE order tracking, Past orders view, Profile form
  history.js          chat history sidebar and mobile drawer
  voice.js            real-time rolling voice dictation, audio-reactive meter, TTS
  group.js            group orders and shareable /?group=CODE invite links
  dom.js              safe DOM builder (el), API client, chat SSE reader
.github/workflows/    tests.yml (CI on push/PR) and keep-awake.yml (10-min /readyz ping)
evals/                run_evals.py, rehearsal.py and results/ (the reports of each run)
tests/                pytest suite (real embedded PostgreSQL)
data/                 the dataset, as shipped
```
