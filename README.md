# twiggy-genie

AI food ordering over MCP: Twiggy commerce backend, MCP server and Genie chat agent, with safety checks in code.

## Status

Built in phases. This table is updated as each phase lands.

| Phase | What | State |
|---|---|---|
| 1 | Database, dataset seed, sign-up, login, profile, API tokens, `POST /api/eval/token` | Done |
| 2 | Commerce core: search, ETA, carts, guardrails, confirmations, orders, simulator | Not started |
| 3 | MCP server at `/mcp` | Not started |
| 4 | Deployment | Not started |
| 5-6 | Genie agent and web app | Not started |
| 7 | Evals | Not started |

The `/mcp` endpoint does not exist yet. A test token can already be created and
used against the HTTP API below.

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
| `GET /healthz`, `GET /readyz` | Health checks | No |

Errors always have the shape `{"error": {"code": "...", "message": "..."}}`.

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
  routes.py        HTTP routes
  seed.py          loads the dataset
tests/             pytest suite
data/              the dataset, as shipped
```
