# AGENTS.md

attribution: on

Before a product, data, polling or interface decision, read `docs/principles.md` and name the rule that decides it. Ask Semyon when none does. Only he changes a confirmed rule.

Name the goal in `docs/goals.md` that a piece of work moves before starting it. If none fits or it hits a non-goal, ask Semyon. Only he changes targets.

- Merging to `main` deploys to production through Jenkins (`/home/semyon/server-stacks/irish-rail`). Deploys between 02:00 and 04:00 clash with the nightly `pg_dump`.
- The production database is a live collector with months of history. Migrations run on every deploy, so a migration must never rewrite or drop existing rows. `scripts/validate-deploy-contract.sh` rejects the statements that would.
- Never commit `stack.env` or any key. `.env.production.example` is the template, and CI rejects tracked secrets.
