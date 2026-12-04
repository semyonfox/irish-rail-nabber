# ADR-0006. Deployment replays SQL and preserves API timeouts

The migrator replays schema.sql and all migrations against the same collector
on every deploy. Validate numbering and reject destructive statements before
deployment. Keep exceptions explicit by filename and statement.

The API cancels chat work at 110 seconds. Nginx and the dashboard client allow
enough time for its structured timeout to reach the browser. The proxy also
stays within the outer proxy's request budget. Changes to these deadlines
need to preserve that ordering.
