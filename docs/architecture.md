# Architecture

Read this before changing ingestion, the database or the public site. `main` is the only long-lived branch and the one Jenkins deploys. Bus collection is in [buses.md](buses.md), weather and traffic in [context-data.md](context-data.md).

```
Irish Rail Realtime API ──► rail daemon ──┐
Met Éireann, TII ─────────► (context) ────┤
NTA GTFS + GTFS-Realtime ─► bus daemon ───┤
                                          ▼
TimescaleDB ◄──sqlx──► API (Rust: GraphQL, live stream, auth, billing, chat) ◄──► Polar.sh
                            ▲
                            │ Clerk bearer token
                            ▼
                      dashboard (React 19, nginx)
                            ▲
                    Cloudflare Tunnel
                            ▲
                    traein.semyon.ie
```

## Services

| Service | Language | Job | Doc |
|---------|----------|-----|-----|
| `migrate` | Python image, one-shot | applies `schema.sql`, then every file in `migrations/` | [deployment.md](deployment.md#migrations) |
| `daemon` | Python | polls Irish Rail, dedups, writes time series, runs weather and traffic collection | [scraper.md](scraper.md) |
| `bus-daemon` | Python | imports NTA GTFS and polls bus trip updates, vehicles and alerts | [buses.md](buses.md) |
| `api` | Rust (Axum) | GraphQL, the `/live/rail` stream, auth, billing and tool-grounded rail chat | [api.md](api.md) |
| `dashboard` | TypeScript (React) | rail map, station and bus UI, account, pricing | [dashboard.md](dashboard.md) |
| `db` | PostgreSQL 18 + TimescaleDB | hypertables and relational tables | [scraper.md](scraper.md#schema), [buses.md](buses.md#tables), [auth-billing.md](auth-billing.md#schema) |

`daemon` and `bus-daemon` run from the same image (`Dockerfile`). The long-running daemons set `SKIP_DB_MIGRATIONS`, so only `migrate` changes the schema. The dashboard never reaches the database directly. Everything goes through the API.

## Data model at a glance

```
stations (static)                ── reference codes used by every rail table
train_snapshots (hypertable)     ── train positions (lat/lon, status)
train_snapshots_hacon            ── HACON feed snapshots
station_events  (hypertable)     ── arrival/departure board entries
train_movements (hypertable)     ── per-train per-stop movement log
delay_history_hourly             ── hourly delay rollup
rail_segment_delay_hourly etc.   ── finished-day segment and dwell totals
rail_service_alerts              ── connect.irishrail.ie notices
fetch_history                    ── audit of every upstream call, pruned after 30 days

transit_feed_versions            ── immutable NTA static-feed identities
bus_agencies/routes/trips/stops  ── versioned GTFS reference data
bus_stop_times, bus_shape_points ── timetable and geometry for active versions
bus_stop_live                    ── current stop-board predictions
bus_vehicle_positions            ── current full-feed bus locations
bus_*_observations               ── compressed prediction, trip and vehicle archives
bus_segment_delay_hourly         ── finished-trip segment rollups

weather_*, traffic_*             ── Met Éireann and TII context data

users                            ── account, role, polar_customer_id
billing_webhook_events           ── Polar replay protection
```

Full DDL and rationale are in [scraper.md](scraper.md#schema), [buses.md](buses.md#tables) and [auth-billing.md](auth-billing.md#schema).

## Compression and retention

`schema.sql` first schedules rail compression after 7 days. `migrations/019_train_compression.sql` then sets a 1 day chunk interval and compresses rail hypertables after 2 days. The bus archive hypertables compress after 3 hours (`migrations/014_bus_observation_archive.sql`).

There is no `add_retention_policy` anywhere in this repository, so no observation history is dropped automatically. Row deletion is daemon code and never touches observation history: `prune_fetch_history` deletes `fetch_history` older than 30 days, the bus cleanup task expires working-table rows once their final state is archived, retired timetable versions lose their stop times and shape points ([buses.md](buses.md)), and rollup days are rebuilt in place. Plan disk capacity for an archive that only grows.

## Request shapes

- **Anonymous web visitor**: dashboard → `/graphql` and `/live/rail` → Postgres. Public resolvers only.
- **Free-tier user**: Clerk session token → `/graphql`. Middleware injects the local `AuthUser`, and resolvers gate analytics behind its Polar-managed role.
- **Paid user (assistant)**: dashboard → `/api/chat` → API `/chat` → bounded internal GraphQL tool calls → Postgres. The handler checks the plan before any model request.
- **Polar webhook**: Polar → `/billing/webhook` → signature check → role update in `users`.

`dashboard/nginx.conf` proxies `/graphql`, `/live/rail`, `/auth/`, `/billing/`, `/api/chat` and `/health` to the API. Everything else is the single-page app. A new browser-facing API prefix needs a `location` there.

## Local vs prod

The repository `docker-compose.yml` is the development contract. Production uses `/home/semyon/server-stacks/irish-rail/stack.yaml` and a private `stack.env`, and Jenkins deploys to that directory. Differences worth knowing:

- production has no `cloudflared` service of its own. The dashboard joins the shared `ingress` network and the homelab tunnel serves `traein.semyon.ie`
- production mounts the GTFS ZIP archive from `/home/semyon/data/irish-rail/bus-gtfs` and imports `GTFS_All.zip`, where the repo compose file uses the `bus_gtfs_archives` volume and `GTFS_Realtime.zip`
- `stack.yaml` sets `CORS_ORIGINS=https://traein.semyon.ie`, and Clerk production keys and Polar keys come from `stack.env`
- the database mounts the named volume `irish-rail-nabber_postgres_data` at `/var/lib/postgresql`. Never recreate it without a verified backup

Backups are not in this repository. They are the 02:00 NAS cron and the 04:30 Backblaze B2 timer under `/home/semyon/server-stacks/backups`. See [deployment.md](deployment.md#backups-and-recovery).

## Where to add a feature

1. Poll rail data from `daemon.py` or bus data from `bus_daemon.py`, next to the existing `schedule_task` calls. Put parsing and SQL in `rail/` or `bus/`. Reuse the content-hash dedup described in [scraper.md](scraper.md#deduplication).
2. Store it in the next numbered file under `migrations/`. Migrations run on every deploy against a live database with months of data, so never rewrite or drop existing rows in one.
3. Read it from a resolver under `api/src/schema/` and register new query objects in `api/src/schema/mod.rs`. Clamp numeric arguments the way `api/src/schema/bounds.rs` does.
4. Show it from `dashboard/src` and add a route in `dashboard/src/App.tsx`. Add an nginx `location` if the browser calls a new API prefix.

## Where things live in the repo

```
.
├── api/                  Rust Axum service           (docs/api.md)
├── dashboard/            React + Vite+ UI            (docs/dashboard.md)
├── mobile/               Expo app                    (mobile/README.md)
├── daemon.py             rail collector, entry point (docs/scraper.md)
├── rail/                 rail parsing, rows, notices and rollups
├── context_collector.py  weather and traffic         (docs/context-data.md)
├── bus_daemon.py         bus collector, entry point  (docs/buses.md)
├── bus/                  bus parsing, storing, static import and cleanup
├── migrations/           SQL migrations
├── scripts/              one-off operator scripts, piped into containers
├── docs/                 this folder
├── docker-compose.yml    local orchestration         (docs/deployment.md)
└── Jenkinsfile           build, candidate check and deploy
```
