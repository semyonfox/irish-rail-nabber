#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

OUT_FILE=""
TAG_NAME="default"
PASS_ARGS=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --out)
      OUT_FILE="$2"
      shift 2
      ;;
    --tag)
      TAG_NAME="$2"
      PASS_ARGS+=("--tag" "$2")
      shift 2
      ;;
    -h|--help)
      cat <<'EOF'
Usage: tools/bench/run.sh [options]

Options:
  --only <csv>        Suites to run: api,daemon,db,frontend,cold_start (default: all)
  --iterations <n>    Iterations per scenario (default: 20)
  --tag <name>        Variant/tag label stored in JSON output (default: default)
  --api-url <url>     Also benchmark a live API base URL (/health, /graphql)
  --db-url <url>      Benchmark a live PostgreSQL DB with read-only EXPLAIN ANALYZE
  --no-docker-db      Skip starting a throwaway Docker Postgres container when --db-url is unset
  --upstream          Also probe live upstream api.irishrail.ie endpoints
  --skip-build        Reuse existing dashboard/dist instead of running pnpm build
  --out <path>        Output JSON path (default: tools/bench/results/<ts>-<tag>-<sha>.json)
  -h, --help          Show this help
EOF
      exit 0
      ;;
    *)
      PASS_ARGS+=("$1")
      shift
      ;;
  esac
done

if [[ -z "${OUT_FILE}" ]]; then
  SHORT_SHA="$(git -C "${REPO_ROOT}" rev-parse --short HEAD 2>/dev/null || echo "nogit")"
  TS="$(date -u +%Y%m%dT%H%M%SZ)"
  SAFE_TAG="$(printf '%s' "${TAG_NAME}" | tr -cs 'A-Za-z0-9._-' '-')"
  OUT_FILE="${SCRIPT_DIR}/results/${TS}-${SAFE_TAG}-${SHORT_SHA}.json"
fi

python3 "${SCRIPT_DIR}/bench_runner.py" --out "${OUT_FILE}" "${PASS_ARGS[@]}"

python3 - "${OUT_FILE}" <<'PY'
import json, sys

path = sys.argv[1]
with open(path, encoding="utf-8") as f:
    data = json.load(f)

host = data.get("host", {})
print(f"Benchmark complete: {path}")
print(f"Commit:    {data['commit']} ({data.get('branch', '')}, dirty={data.get('dirty')})")
print(f"Variant:   {data.get('variant', 'default')}")
print(f"Timestamp: {data['timestamp']}")
print(
    f"Host:      {host.get('cores', '?')} cores | "
    f"load1 {host.get('load1_start', '?')} -> {host.get('load1_end', '?')} | "
    f"kernel {host.get('kernel', '?')} | {host.get('runtime', '?')}"
)
for note in data.get("notes", []):
    print(f"Note:      {note}")
print()
print(f"{'Scenario':<34} {'Metric':<26} {'Value':>14}")
print("-" * 78)
for scenario, metrics in data["scenarios"].items():
    first = True
    for metric, value in metrics.items():
        s_col = scenario if first else ""
        first = False
        if isinstance(value, float) and not value.is_integer():
            val_str = f"{value:,.3f}"
        else:
            val_str = f"{int(value):,}"
        print(f"{s_col:<34} {metric:<26} {val_str:>14}")
PY
