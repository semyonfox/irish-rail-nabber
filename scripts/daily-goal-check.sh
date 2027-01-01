#!/usr/bin/env bash
# called every 2 minutes. the first call after 09:00 UTC does the check and later ones
# only repeat the day's verdict, so a bad day keeps the systemd unit failed
set -euo pipefail

results=${TRAEIN_DAILY_RESULTS:-$HOME/.local/share/traein-daily-check/results.log}
url=${TRAEIN_GRAPHQL_URL:-https://traein.semyon.ie/graphql}
now=${TRAEIN_CHECK_NOW:-$(date -u +%FT%H:%MZ)}
today=${now:0:10}

verdict() {
  [[ $(tail -n 1 "$results") == "$today ok "* ]] || { tail -n 1 "$results" >&2; exit 1; }
  exit 0
}

mkdir -p "$(dirname "$results")"
touch "$results"
exec 9>>"$results"
flock 9

last=$(tail -n 1 "$results" | cut -d ' ' -f 1)
[[ "$last" == "$today" ]] && verdict
[[ "${now:11:2}" < 09 ]] && exit 0

if [[ -n "$last" ]]; then
  day=$(date -u -d "$last + 1 day" +%F)
  while [[ "$day" < "$today" ]]; do
    echo "$day FAIL no check ran" >&9
    day=$(date -u -d "$day + 1 day" +%F)
  done
fi

ask() {
  curl -fsS -m 20 --retry 2 --retry-delay 5 --retry-all-errors \
    -H 'Content-Type: application/json' -d "{\"query\":\"$1\"}" "$url" || true
}

# hours when NTA answered and listed no buses, as on Christmas Day, are not holes
yesterday=$(date -u -d "$today - 1 day" +%F)
quiet_hours() {
  docker exec -i irish_rail_db sh -c \
    'PGOPTIONS="-c default_transaction_read_only=on -c statement_timeout=20s" psql -X -q -At -U "$POSTGRES_USER" -d "$POSTGRES_DB"' \
    <<<"SELECT to_char(date_trunc('hour', fetched_at), 'HH24') FROM fetch_history
        WHERE endpoint = 'nta_trip_updates' AND status IN ('success', 'skipped')
          AND fetched_at >= '$yesterday' AND fetched_at < '$today'
        GROUP BY 1 HAVING max(record_count) = 0 ORDER BY 1" || echo unknown
}

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
ask '{ railFeedStatus { endpoint stale } busRealtimeStatus { isLive } }' > "$work/live" &
ask '{ busDelayHistory(hours: 72) { bucket } }' > "$work/history" &
quiet_hours > "$work/quiet" &
wait

problems=()

feeds=$(jq -r '.data.railFeedStatus | length' "$work/live" 2>/dev/null || true)
stale=$(jq -r '[.data.railFeedStatus[] | select(.stale) | .endpoint] | join(",")' "$work/live" 2>/dev/null || true)
live=$(jq -r '.data.busRealtimeStatus.isLive' "$work/live" 2>/dev/null || true)
if [[ "${feeds:-0}" -eq 0 ]]; then
  stale=unknown
  problems+=("no rail feed status")
elif [[ -n "$stale" ]]; then
  problems+=("stale: $stale")
fi
[[ "$live" == true ]] || problems+=("buses not live")

missing=unknown
quiet=""
if jq -e '.data.busDelayHistory | type == "array"' "$work/history" > /dev/null 2>&1; then
  missing=""
  for hour in {00..23}; do
    jq -e --arg h "${yesterday}T$hour" 'any(.data.busDelayHistory[]; .bucket[0:13] == $h)' "$work/history" > /dev/null && continue
    if grep -qx "$hour" "$work/quiet"; then
      quiet+="${quiet:+,}$hour"
    else
      missing+="${missing:+,}$hour"
    fi
  done
  [[ -z "$missing" ]] || problems+=("no bus history at $missing UTC on $yesterday")
else
  problems+=("no bus history answer")
fi

line="checked=$now rail_feeds=${feeds:-0} stale=${stale:-none} buses_live=${live:-unknown} history_day=$yesterday missing_hours=${missing:-none} no_bus_hours=${quiet:-none}"
if ((${#problems[@]})); then
  printf -v why '%s; ' "${problems[@]}"
  echo "$today FAIL $line why=\"${why%; }\"" >&9
else
  echo "$today ok $line" >&9
fi
verdict
