# Bella&Bona Growth OS

Phase 1 foundation: a Python 3.11 FastAPI modular monolith on SQLite (PostgreSQL-compatible via `DATABASE_URL`) with an evidence-first schema for 18 entities, config-driven city/industry/persona settings, a global simulation mode, a qualification gate service, a JSON API and a plain English application shell.

It never fabricates company facts: missing values are `NULL`/`unknown`, only the default campaign (pure configuration) is seeded, and simulated activity is excluded from real metrics.

## Stack

Python 3.11, FastAPI, SQLAlchemy 2, Pydantic v2 / pydantic-settings, Jinja2, htmx, Alpine.js, Chart.js (vendored), pytest. One process, one SQLite file, no queue or Docker.

## Folder map

```
app/
  main.py            create_app(settings), lifespan, middleware, error handlers
  settings.py        env-driven settings
  cli.py             init-db | migrate | config-check | seed-default-campaign | version
  core/              config loader, safety guard, logging, errors
  db/                base, session, migrations, bootstrap, models/ (18 entities)
  modules/           service layer: campaigns, companies, qualification, dashboard, capabilities
  api/               Pydantic schemas + routers (/api/v1)
  web/               Jinja templates, static assets, routes
config/              YAML: cities, industries, personas, scoring, offer, campaign_defaults, providers
tests/               pytest suite (isolated temp SQLite per test)
start.ps1            one-command Windows startup
```

## Setup

```powershell
uv venv .venv --python 3.11
uv pip install --python .venv\Scripts\python.exe -r requirements.txt
Copy-Item .env.example .env
.venv\Scripts\python.exe -m app.cli init-db
.venv\Scripts\python.exe -m app
```

`start.ps1` creates `.venv` if missing, installs requirements when needed, runs `init-db` and starts the server. It does not create `.env`; without one the defaults below apply. Paths are resolved from the project root, so the space in the folder name is fine.

Plain `pip` works too: `python -m venv .venv` then `pip install -r requirements.txt`.

## Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `APP_ENV` | `development` | Environment label |
| `APP_HOST` / `APP_PORT` | `127.0.0.1` / see `.env.example` | Bind address for `python -m app` |
| `DATABASE_URL` | `sqlite:///data/growth_os.db` | Relative SQLite paths resolve against the project root |
| `SIMULATION_MODE` | `true` | Global simulation flag |
| `LOG_LEVEL`, `LOG_DIR` | `INFO`, `logs` | Console plus rotating `logs/app.log` |
| `CONFIG_DIR` | `config` | Location of the YAML files |

## Configuration files (`config/`)

`cities.yaml` (Nuremberg default, Berlin, Hamburg), `industries.yaml`, `personas.yaml`, `scoring.yaml` (weights must sum to 100), `offer.yaml` (`value_props` deliberately empty), `campaign_defaults.yaml` (50+ employees, 20 qualified leads, 30 days), `providers.yaml` (AI `disabled`, env var names only). Switching city is a config/API change, not a code change.

## API (`/api/v1`)

`GET /health`, `GET /capabilities`, `GET /simulation`, `GET /config/campaign`, `GET /config/cities`, `POST|GET /campaigns`, `GET /campaigns/{id}`, `POST|GET /companies` (duplicate -> 409), `GET /companies/{id}`, `POST|GET /companies/{id}/evidence`, `GET /evidence/{id}`, `GET /dashboard/summary`. Interactive docs at `/docs`, schema at `/openapi.json`.

## Web shell

Overview, Lead Discovery, Companies, Outreach, Voice Agent, Creative Studio, CRM, Lead Magnet, Analytics, Settings. Overview, Companies and Settings are live; the rest are marked Planned.

Companies shows 25, 50 or 100 rows at a time. Search, filters, sort order and page live in the URL and survive opening a company; density and visible columns are stored per browser. Company marks show initials. To use a logo you may use, place it as `app/web/static/img/logos/<domain>.svg` (or .png, .webp); nothing is downloaded.

## Tests

```powershell
.venv\Scripts\python.exe -m pytest
```

## Simulation policy

`SIMULATION_MODE` defaults to on. `email_send`, `linkedin_message`, `outbound_call` and `ad_publish` are blocked by `assert_external_action_allowed` (and stay blocked even with simulation off, since Phase 1 has no sending path). Records carry `is_simulated`; simulated interest can never make a company `qualified`, and `count_real_qualified_leads` counts only real, qualified companies with a real interest signal.

## Qualification gates

Stages: `discovered -> enriched -> icp_matched -> outreach_ready -> interested | qualified` (plus `disqualified`). Three independent gates: ICP fit (industry, location, employee count and, for discovered companies, identity), a named decision-maker flagged `is_purchasing_decision_maker`, and genuine non-simulated interest. A managing-director title alone is never a buyer.

`app/discovery/icp.py` is the only ICP evaluation. Discovery status (`app/discovery/status.py`) and pipeline stage (`app/modules/qualification/service.py`) both read it, and neither uses the other's result as proof. Each criterion is *confirmed*, *incomplete* (missing, weak or contradictory: never a rejection) or *negative* (evidence contradicts it). Adding evidence, a location or an industry correction, or restoring a company, evaluates it again at once. A discovered company is `enriched` when research found a fact beyond the directory listing, and `icp_matched` only when all four criteria are confirmed, including a headcount for a verified site inside the radius. Restoring overrules contradicting evidence but never makes a match.

**Food companies** (`app/discovery/food.py`, word lists under `food` in `config/discovery.yaml`): making food is `industrial`, food technology is `technology`. Trade, farming or a bare food word stays `food_beverage` with low confidence and needs a check. Suppliers that name the food industry as a customer are not food companies. Restaurants, cafés and brewery inns are excluded only on positive evidence; the company behind them is kept.

**Site headcounts** (`app/discovery/headcount.py`) are *verified* or *estimated*, and pages, API and CSV always say which. An estimate counts only with a source link and excerpt, a documented method (`ESTIMATION_METHODS`; send `estimation_method` with the evidence) and a confidence level. Without one of them, or when a number has no evidence at all, it is shown but neither confirms nor rules out a company.

`python scripts/headcount_gap.py [database file] [--json FILE]` lists, read-only, the companies that lack only a site headcount, per campaign and town with the reason.

## Schema migrations

`app/db/migrations.py` is a small versioned runner (`schema_migrations` table, `CURRENT_SCHEMA_VERSION = 1`). Steps are non-destructive and idempotent; run with `python -m app.cli migrate`. Alembic is deliberately not used in Phase 1.

## Phase 1 limitations

- No discovery, scraping, scoring computation, message generation, voice, creative or calculator logic; those pages are placeholders.
- No LLM calls or provider keys; AI mode is `disabled`.
- No authentication; local development only.
- `/docs` uses FastAPI's default Swagger UI, which loads its assets from a CDN and needs internet access. The app shell itself uses vendored assets.
- `disqualified` is recomputed rather than terminal, and city names use one spelling (for example "Nürnberg" does not match "Nuremberg"); both are tracked as follow-ups.
- Visual design is intentionally plain; Phase 2 restyles it.

## Phase 3: company discovery engine

`/discovery` runs a real, asynchronous research job and stores what it finds in the existing `companies` tables (schema v3).

- **Sources** (`config/discovery.yaml`, `app/discovery/providers/`): OpenStreetMap via Overpass (bulk office/works/industrial sites), Wikidata SPARQL (published company data and employee counts, company classes only) and an official-website verifier (homepage + Impressum/about page, robots.txt respected; evidence only, no contacts). Directories, listings and search-result scraping are registered but **disabled** because no machine-readable access with permitting terms was identified. Add a provider by implementing `discover(ctx)` and registering it in the YAML.
- **Resilience**: per-host rate limiting, timeouts, exponential backoff with jitter, `Retry-After`, DB response cache (`http_cache`), per-provider error isolation, partial results kept, "Retry failed sources".
- **Relevance**: unknown employee counts are never excluded (`research_status = needs_enrichment`); a company is only `icp_match` (green) with verified employee evidence, confirmed identity and a selected industry. Discovery alone never makes a qualified lead; nothing is sent or contacted.
- **Cities**: any German city can be added from the UI (Nominatim lookup, stored in `search_cities`) or in `config/cities.yaml`. Every city gets its own campaign; runs never touch another city's data.
- **Tests**: the pytest suite (`tests/test_discovery.py`) uses fakes and a mock HTTP transport only; real-network runs are done from the Discover page.
- **Known limits**: Wikidata rate-limits aggressively (HTTP 429 is common; retry from the UI); at most 600 low-signal OSM records are saved per run; OSM tiles are for light use only.
