# twiggy-genie

AI food ordering over MCP: Twiggy commerce backend, MCP server and Genie chat agent, with safety checks in code.

## Status

Built in nine phases, each on its own branch. This table is updated as each
phase lands.

| # | Phase | What it delivers | State |
|---|---|---|---|
| 1 | Foundation | Database tables, dataset seed, sign-up, login, profile, API tokens, `POST /api/eval/token` | Done |
| 2 | Commerce core | Search with filters and delivery ETA, menus, carts, diet and allergen guardrails, confirmation ids, orders, order-status simulator | Done |
| 3 | MCP server | The 8 required tools at `/mcp` (plus cart-edit, profile and order-history tools), typed input and output schemas, a bearer token per user, error codes, a tool-call log, attack tests | Not started |
| 4 | First deploy | A live public URL on a free host, checked from outside | Not started |
| 5 | Genie agent | Chat ordering on the same MCP tools, the "wait for yes" gate in code, ask-or-act rules, a pre-preview check of what the user asked for, "your usual" | Not started |
| 6 | Genie website | Streaming chat, tool-call cards, live cart panel, profile form, live order tracking | Not started |
| 7 | Evals | A script that runs all 40 sample intents end to end, a rehearsal of the hidden tests, results reported here | Not started |
| 8 | Docs and polish | `ARCHITECTURE.md`, final README, checks on every push, demo video | Not started |
| 9 | Bonus | Hinglish, time-of-day and weather suggestions, voice, group orders | Not started |

Not there yet: the `/mcp` endpoint, the Genie chat, a deployed URL and eval
results. A test token can already be created and used against the HTTP API
below.

## Run it locally

Developed and tested on Python 3.15 on Windows. No database install is needed:
when `DATABASE_URL` is empty the service starts its own PostgreSQL from a Python
package and keeps the data in `.data/pg`.

```bash
python -m venv .venv
source .venv/Scripts/activate        # Windows (Git Bash). macOS/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn twiggy.main:app --port 8000
```

The first start takes about 10 seconds: it creates the tables and loads the
120 restaurants and 3,000 dishes from `data/`. Settings are listed in
`.env.example`; copy it to `.env` to change them.

## Get a test token

`POST /api/eval/token` creates a fresh user with the profile you send and
returns a bearer token for that user. Every field is optional.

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

## HTTP API so far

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
| `POST /api/orders/{id}/cancel` | Cancel an order | Yes |
| `GET /healthz`, `GET /readyz` | Health checks | No |

Errors always have the shape `{"error": {"code": "...", "message": "..."}}`.

## Commerce rules

All of these live in the commerce core, underneath the HTTP routes (and later
the MCP tools), so no client can skip them.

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

The tests run against a real PostgreSQL (the embedded one), not a mock.

## Layout

```
twiggy/            application code
  migrations/      numbered SQL files, applied on start
  accounts.py      users, profiles, tokens (plain SQL)
  profile_rules.py one place that decides what a diet, allergen, city, budget mean
  security.py      password hashing and tokens
  routes.py        HTTP routes: accounts, profile, tokens
  seed.py          loads the dataset
  guardrails.py    diet, allergen, closed-restaurant and big-order rules
  sanitize.py      strips instruction-like text from restaurant descriptions
  catalogue.py     search and menus (in memory)
  geo.py           distance and travel time
  carts.py         carts
  orders.py        confirmation ids, placing, tracking, cancelling
  simulator.py     order status from elapsed time
  commerce_routes.py  HTTP routes: search, menu, cart, orders
tests/             pytest suite
data/              the dataset, as shipped
```
