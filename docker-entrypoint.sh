#!/bin/bash
set -e

: "${DATABASE_URL:?set DATABASE_URL}"

# every other service waits for migrate, so refusing here stops the whole copy.
# only a plain host of db passes, query overrides like ?host= don't
if [ -n "${OWN_DB_ONLY:-}" ] && ! [[ "$DATABASE_URL" =~ ^postgres(ql)?://([^/@?#]*@)?db(:[0-9]+)?/[^?#]*$ ]]; then
  echo "this is the copy $OWN_DB_ONLY, so DATABASE_URL must point at its own db service" >&2
  exit 1
fi

echo "Waiting for TimescaleDB to be ready..."
until psql -v ON_ERROR_STOP=1 "$DATABASE_URL" -c "SELECT 1" >/dev/null 2>&1; do
  sleep 1
done

if [ "${SKIP_DB_MIGRATIONS:-0}" != "1" ]; then
  echo "Database is ready. Initializing schema..."
  psql -v ON_ERROR_STOP=1 "$DATABASE_URL" < schema.sql

  # migrations run in order on every replay, so their statements must be safe to repeat
  if [ -d "/app/migrations" ]; then
    echo "Running migrations..."
    for migration in /app/migrations/*.sql; do
      if [ -f "$migration" ]; then
        echo "  Applying $(basename "$migration")..."
        psql -v ON_ERROR_STOP=1 "$DATABASE_URL" < "$migration"
      fi
    done
    echo "Migrations complete."
  fi
else
  echo "Database is ready. Migrations already completed by the migrate service."
fi

echo "Starting process..."
exec "$@"
