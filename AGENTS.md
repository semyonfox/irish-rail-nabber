# AGENTS.md

attribution: on

- `main` is the only long-lived branch. Jenkins deploys it to the homelab stack in `/home/semyon/server-stacks/irish-rail`.
- The production database is a live collector with months of history. Migrations run on every deploy, so a migration must never rewrite or drop existing rows. `scripts/validate-deploy-contract.sh` rejects the statements that would. Deploys between 02:00 and 04:00 clash with the nightly `pg_dump`.
- Never commit `stack.env` or any key. `.env.production.example` is the template, and CI rejects tracked secrets.
