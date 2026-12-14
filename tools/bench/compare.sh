#!/usr/bin/env bash
set -euo pipefail

if [[ $# -lt 2 ]]; then
  cat <<'EOF' >&2
Usage: tools/bench/compare.sh <baseline.json> <candidate.json> [--threshold <pct>] [--fail-on-regression]

Compares two benchmark JSON files produced by tools/bench/run.sh.
Options:
  --threshold <pct>       Regression threshold percentage (default: 5)
  --fail-on-regression    Exit with code 1 if any checked metric regresses beyond --threshold

When either run recorded host load1 > cores, prints a high-load warning and
automatically evaluates wall-clock timed scenarios on min_ms (plus load-independent
metrics like cpu_ms_per_iter, *_bytes, peak_alloc_kb, db_queries_per_req).
EOF
  exit 2
fi

BASELINE="$1"
CANDIDATE="$2"
shift 2

THRESHOLD="5"
FAIL_ON_REGRESSION="0"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --threshold)
      THRESHOLD="$2"
      shift 2
      ;;
    --fail-on-regression)
      FAIL_ON_REGRESSION="1"
      shift
      ;;
    -h|--help)
      echo "Usage: tools/bench/compare.sh <baseline.json> <candidate.json> [--threshold <pct>] [--fail-on-regression]"
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

python3 - "${BASELINE}" "${CANDIDATE}" "${THRESHOLD}" "${FAIL_ON_REGRESSION}" <<'PY'
import json, sys

base_path, cand_path, threshold_str, fail_flag = sys.argv[1:5]
threshold = float(threshold_str)
fail_on_regression = fail_flag == "1"

with open(base_path, encoding="utf-8") as f:
    base = json.load(f)
with open(cand_path, encoding="utf-8") as f:
    cand = json.load(f)

HIGHER_IS_BETTER = {
    "dedup_pct",
    "ops_per_sec",
    "req_per_sec",
    "rps",
    "throughput",
    "cache_hit_pct",
}
NEUTRAL_METRICS = {
    "n",
    "rows_returned",
    "asset_count",
    "chunk_count",
    "file_count",
    "resource_count",
}
NOISY_WALL_METRICS = {"p50_ms", "p95_ms", "max_ms", "mean_ms", "build_time_ms"}


def host_loaded(doc):
    host = doc.get("host") or {}
    cores = host.get("cores")
    l_start = host.get("load1_start")
    l_end = host.get("load1_end")
    if not cores:
        return False, None, None
    peak = max(v for v in (l_start, l_end) if v is not None) if (l_start is not None or l_end is not None) else None
    if peak is None:
        return False, cores, None
    return peak > cores, cores, peak


base_loaded, base_cores, base_peak = host_loaded(base)
cand_loaded, cand_cores, cand_peak = host_loaded(cand)
high_load = base_loaded or cand_loaded

print(
    f"Baseline:  {base.get('commit', '?')[:12]} "
    f"[{base.get('variant', base.get('tag', 'default'))}] "
    f"dirty={base.get('dirty', '?')} @ {base.get('timestamp', '?')} ({base_path})"
)
print(
    f"Candidate: {cand.get('commit', '?')[:12]} "
    f"[{cand.get('variant', cand.get('tag', 'default'))}] "
    f"dirty={cand.get('dirty', '?')} @ {cand.get('timestamp', '?')} ({cand_path})"
)

if high_load:
    parts = []
    if base_loaded:
        parts.append(f"baseline load1={base_peak:.2f} > {base_cores} cores")
    if cand_loaded:
        parts.append(f"candidate load1={cand_peak:.2f} > {cand_cores} cores")
    print(
        f"\nWARNING: high host load detected ({'; '.join(parts)}). "
        "Auto-comparing timed scenarios on min_ms (and load-independent metrics) for regression checks."
    )

print()
print(f"{'Scenario':<32} {'Metric':<24} {'Baseline':>12} {'Candidate':>12} {'Delta %':>10} {'Status':<10}")
print("-" * 106)

base_sc = base.get("scenarios", {})
cand_sc = cand.get("scenarios", {})
all_scenarios = sorted(set(base_sc.keys()) | set(cand_sc.keys()))

regressions = []
skipped_due_to_load = 0


def fmt(v):
    if v is None:
        return "-"
    if isinstance(v, float) and not v.is_integer():
        return f"{v:,.3f}"
    return f"{int(v):,}"


for sc in all_scenarios:
    bm = base_sc.get(sc, {})
    cm = cand_sc.get(sc, {})
    has_min_ms = "min_ms" in bm and "min_ms" in cm
    all_metrics = sorted(set(bm.keys()) | set(cm.keys()))
    first = True
    for m in all_metrics:
        bv = bm.get(m)
        cv = cm.get(m)
        sc_col = sc if first else ""
        first = False

        if bv is None:
            print(f"{sc_col:<32} {m:<24} {'-':>12} {fmt(cv):>12} {'NEW':>10} {'NEW':<10}")
            continue
        if cv is None:
            print(f"{sc_col:<32} {m:<24} {fmt(bv):>12} {'-':>12} {'REMOVED':>10} {'REMOVED':<10}")
            continue

        diff = cv - bv
        if bv == 0:
            pct = 0.0 if cv == 0 else float("inf")
        else:
            pct = (diff / bv) * 100.0

        if m in NEUTRAL_METRICS or abs(pct) < 1.0:
            status = "UNCHANGED"
        elif m in HIGHER_IS_BETTER:
            status = "IMPROVED" if diff > 0 else "REGRESSED"
        else:
            status = "IMPROVED" if diff < 0 else "REGRESSED"

        ignore_for_gate = high_load and has_min_ms and (m in NOISY_WALL_METRICS)
        status_label = f"{status}*" if (ignore_for_gate and status == "REGRESSED") else status

        pct_str = "inf" if pct == float("inf") else f"{pct:+.1f}%"
        print(f"{sc_col:<32} {m:<24} {fmt(bv):>12} {fmt(cv):>12} {pct_str:>10} {status_label:<10}")

        if status == "REGRESSED":
            reg_pct = -pct if m in HIGHER_IS_BETTER else pct
            if reg_pct > threshold:
                if ignore_for_gate:
                    skipped_due_to_load += 1
                else:
                    regressions.append((sc, m, pct_str))

print()
if high_load and skipped_due_to_load:
    print(f"(* {skipped_due_to_load} noisy wall-clock metric(s) ignored under high host load; gated on min_ms instead)")

if regressions:
    print(f"REGRESSIONS ({len(regressions)}) exceeded {threshold:.1f}% threshold:")
    for sc, m, pct_str in regressions:
        print(f"  - {sc}.{m}: {pct_str}")
    if fail_on_regression:
        sys.exit(1)
else:
    print(f"PASS: no gated regressions exceeded {threshold:.1f}% threshold.")
PY
