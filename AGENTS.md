# AGENTS.md

attribution: on

Start at [docs/README.md](docs/README.md) and [docs/architecture.md](docs/architecture.md). The docs folder is the single source of truth, one concern per page.

## Rules

- `main` is the only long-lived branch. Jenkins deploys it to the homelab stack in `/home/semyon/server-stacks/irish-rail`.
- The production database is a live collector with months of history. Migrations run on every deploy, so a migration must never rewrite or drop existing rows. Deploys between 02:00 and 04:00 clash with the nightly `pg_dump`.
- Never commit `stack.env` or any key. `.env.production.example` is the template.

## Checks

These are what CI runs (`.github/workflows/ci.yml`):

- `api/`: `cargo check --all-targets`, `cargo test --all-targets`
- `dashboard/`: `vp check`, `vp test run`, `vp build`
- `mobile/`: `pnpm tsc --noEmit`, `pnpm expo lint`, `pnpm dlx expo-doctor`
- Python: `python -m unittest test_bus_daemon.py test_rail_movements.py test_bus_performance_import.py test_feed_health.py`
- `bash scripts/validate-deploy-contract.sh`
