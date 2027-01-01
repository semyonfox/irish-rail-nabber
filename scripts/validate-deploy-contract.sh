#!/usr/bin/env bash
set -euo pipefail

required_files=(
  .dockerignore
  Dockerfile
  daemon.py
  bus_daemon.py
  docker-compose.yml
  docker-entrypoint.sh
  migrations/011_bus_gtfs.sql
  migrations/012_bus_shapes.sql
  requirements.txt
  schema.sql
  api/Cargo.toml
  api/Cargo.lock
  api/Dockerfile
  api/src/main.rs
  dashboard/Dockerfile
  dashboard/nginx.conf
  dashboard/package.json
  dashboard/pnpm-lock.yaml
)

for required_file in "${required_files[@]}"; do
  if [ ! -r "$required_file" ]; then
    echo "Missing deployment input: $required_file" >&2
    exit 1
  fi
done

if [ ! -d migrations ]; then
  echo "Missing deployment input directory: migrations" >&2
  exit 1
fi

grep -Fq 'route("/health"' api/src/main.rs
grep -Fxq '!bus_daemon.py' .dockerignore
grep -Fq 'COPY bus_daemon.py .' Dockerfile
grep -Fq 'COPY bus/ bus/' Dockerfile
grep -Fq 'COPY rail/ rail/' Dockerfile
grep -Fq '  bus-daemon:' docker-compose.yml
grep -Fq '  migrate:' docker-compose.yml
grep -Fq 'COPY nginx.conf /etc/nginx/conf.d/default.conf' dashboard/Dockerfile
grep -Fq 'apk add --no-cache wget' dashboard/Dockerfile
grep -Fq 'HEALTHCHECK' dashboard/Dockerfile

# with incremental imports a version can reuse an earlier copy's rows, so reading
# the raw tables by version would miss some
if grep -rnE '(FROM|JOIN) bus_(stop_times|shape_points)\b' api/src rail bus/trip_updates.py; then
  echo "Read bus_timetable_stop_times or bus_timetable_shape_points instead" >&2
  exit 1
fi

# the migrator replays schema.sql and every migration on each deploy against
# the live collector. Keep numbering ordered and reject statements that delete
# or rewrite rows. List reviewed exceptions by file and statement
# ADR-0006
allowed_destructive=(
  "migrations/016_retire_legacy_bus_stop_updates.sql:DROP TABLE"
)
destructive='\b(DELETE[[:space:]]+FROM|TRUNCATE|UPDATE[[:space:]]+[[:alnum:]_."]+[[:space:]]+SET|DROP[[:space:]]+(TABLE|SCHEMA|COLUMN|DATABASE)|drop_chunks|add_retention_policy)\b'

expected=1
for migration in migrations/*.sql; do
  name=$(basename "$migration")
  if [[ ! "$name" =~ ^([0-9]{3})_[a-z0-9_]+\.sql$ ]] || ((10#${BASH_REMATCH[1]} != expected)); then
    echo "Migration $name is out of sequence, expected prefix $(printf '%03d' "$expected")" >&2
    exit 1
  fi
  expected=$((expected + 1))
done

for sql in schema.sql migrations/*.sql; do
  statements=$(sed 's/--.*$//' "$sql" | tr '\n' ' ' | { grep -oiE "$destructive" || [ "$?" -eq 1 ]; })
  while IFS= read -r statement; do
    [ -n "$statement" ] || continue
    statement=$(tr -s '[:space:]' ' ' <<<"$statement" | tr '[:lower:]' '[:upper:]' | sed 's/ *$//')
    allowed=false
    for entry in "${allowed_destructive[@]}"; do
      [[ "$sql:$statement" == "$entry"* ]] && allowed=true
    done
    if [ "$allowed" = false ]; then
      echo "$sql runs '$statement' on every deploy. Migrations must never delete or rewrite collected rows" >&2
      exit 1
    fi
  done <<< "$statements"
done

if git grep -nE 'add_retention_policy|drop_chunks' -- '*.py' '*.rs' '*.sql' '*.sh' ':!scripts/validate-deploy-contract.sh'; then
  echo "Collected history has no retention policy. Remove the call above" >&2
  exit 1
elif [ "$?" -ne 1 ]; then
  echo "Could not check the retention policy" >&2
  exit 1
fi

# the dev proxy and nginx must expose the same api prefixes, or a route that
# works under vp dev 404s in production
prefixes=$(sed -n '/proxy: {/,/^  },/p' dashboard/vite.config.ts | grep -oE '^ {6}"/[^"]+"' | tr -d ' "') || {
  echo "Could not read the proxy prefixes from dashboard/vite.config.ts" >&2
  exit 1
}
while IFS= read -r prefix; do
  if ! grep -Eq "location (= )?${prefix}(/| |\{)" dashboard/nginx.conf; then
    echo "dashboard/vite.config.ts proxies $prefix but dashboard/nginx.conf has no location for it" >&2
    exit 1
  fi
done <<< "$prefixes"

echo "Deployment contract valid: ${#required_files[@]} inputs"
