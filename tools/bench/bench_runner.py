#!/usr/bin/env python3
"""Dev-only benchmark runner for irish-rail-nabber (fleet gold-standard schema)."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import os
import platform
import re
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent.parent
for entry in (str(SCRIPT_DIR), str(REPO_ROOT)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from bench_daemon import run_daemon_suite
from bench_db import run_db_suite

UPSTREAM_BASE = "http://api.irishrail.ie/realtime/realtime.asmx"
TIMESTAMP_RE = re.compile(r"<(?:Servertime|Querytime)>[^<]*</(?:Servertime|Querytime)>")


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(math.ceil((p / 100.0) * len(ordered))) - 1))
    return ordered[idx]


def summarize_ms(samples_ms: list[float]) -> dict[str, float]:
    if not samples_ms:
        return {
            "min_ms": 0.0,
            "p50_ms": 0.0,
            "p95_ms": 0.0,
            "max_ms": 0.0,
            "mean_ms": 0.0,
            "n": 0,
        }
    return {
        "min_ms": round(min(samples_ms), 3),
        "p50_ms": round(statistics.median(samples_ms), 3),
        "p95_ms": round(percentile(samples_ms, 95.0), 3),
        "max_ms": round(max(samples_ms), 3),
        "mean_ms": round(statistics.mean(samples_ms), 3),
        "n": len(samples_ms),
    }


def load1() -> float:
    try:
        return round(os.getloadavg()[0], 2)
    except OSError:
        return 0.0


def git_info() -> tuple[str, str, bool]:
    def _run(args: list[str]) -> str:
        try:
            return subprocess.check_output(
                args, cwd=REPO_ROOT, stderr=subprocess.DEVNULL, text=True
            ).strip()
        except Exception:
            return "unknown"

    commit = _run(["git", "rev-parse", "HEAD"])
    branch = _run(["git", "branch", "--show-current"])
    try:
        porcelain = subprocess.check_output(
            ["git", "status", "--porcelain"],
            cwd=REPO_ROOT,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        dirty = bool(porcelain.strip())
    except Exception:
        dirty = False
    return commit, branch, dirty


def runtime_summary() -> str:
    parts = [f"python {platform.python_version()}"]
    for label, cmd in (("node", ["node", "--version"]), ("rustc", ["rustc", "--version"])):
        try:
            out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, text=True).strip()
            parts.append(out if out.lower().startswith(label) else f"{label} {out}")
        except Exception:
            pass
    return " / ".join(parts)


def _http_timed(
    url: str,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 10.0,
) -> tuple[float, int, bytes]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return elapsed_ms, resp.status, data


def run_api_suite(
    iterations: int,
    api_url: str | None,
    include_upstream: bool,
) -> dict[str, dict[str, float]]:
    scenarios: dict[str, dict[str, float]] = {}

    rust_src = SCRIPT_DIR / "rust_geometry_bench.rs"
    with tempfile.TemporaryDirectory(prefix="irish-rail-bench-") as tmpdir:
        bin_path = Path(tmpdir) / "rust_geometry_bench"
        subprocess.run(
            ["rustc", "-O", str(rust_src), "-o", str(bin_path)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        raw = subprocess.check_output(
            [str(bin_path), str(iterations)],
            stderr=subprocess.PIPE,
            text=True,
        )
        scenarios.update(json.loads(raw))

    release_bin = REPO_ROOT / "api" / "target" / "release" / "irish-rail-api"
    if release_bin.is_file():
        scenarios["api_binary"] = {"binary_bytes": float(release_bin.stat().st_size)}

    if api_url:
        base = api_url.rstrip("/")
        targets: list[tuple[str, str, str, bytes | None, dict[str, str]]] = [
            ("api_live_health", "GET", f"{base}/health", None, {}),
            (
                "api_live_graphql_typename",
                "POST",
                f"{base}/graphql",
                json.dumps({"query": "{ __typename }"}).encode(),
                {"Content-Type": "application/json"},
            ),
        ]
        for name, method, url, body, hdrs in targets:
            times: list[float] = []
            sizes: list[int] = []
            errors = 0
            try:
                _http_timed(url, method=method, body=body, headers=hdrs)
            except Exception:
                pass
            for _ in range(iterations):
                try:
                    ms, _, data = _http_timed(url, method=method, body=body, headers=hdrs)
                    times.append(ms)
                    sizes.append(len(data))
                except Exception:
                    errors += 1
            metrics = summarize_ms(times)
            metrics["bytes_avg"] = round(statistics.mean(sizes), 1) if sizes else 0.0
            metrics["errors"] = float(errors)
            scenarios[name] = metrics

    if include_upstream:
        upstream_iters = max(3, min(iterations, 10))
        for endpoint in ("getCurrentTrainsXML", "getHaconTrainsXML"):
            url = f"{UPSTREAM_BASE}/{endpoint}"
            times = []
            sizes = []
            hashes: list[str] = []
            errors = 0
            for _ in range(upstream_iters):
                try:
                    ms, _, data = _http_timed(url, timeout=15.0)
                    times.append(ms)
                    sizes.append(len(data))
                    cleaned = TIMESTAMP_RE.sub("", data.decode("utf-8", errors="ignore"))
                    hashes.append(hashlib.sha256(cleaned.encode()).hexdigest())
                except Exception:
                    errors += 1
            dedup_pct = 0.0
            if len(hashes) > 1:
                unchanged = sum(1 for i in range(1, len(hashes)) if hashes[i] == hashes[i - 1])
                dedup_pct = round(100.0 * unchanged / (len(hashes) - 1), 1)
            m = summarize_ms(times)
            m["bytes_avg"] = round(statistics.mean(sizes), 1) if sizes else 0.0
            m["dedup_pct"] = dedup_pct
            m["errors"] = float(errors)
            scenarios[f"api_upstream_{endpoint}"] = m

    return scenarios


def _gzip_size(path: Path) -> int:
    return len(gzip.compress(path.read_bytes(), compresslevel=9))


def run_frontend_suite(iterations: int, skip_build: bool) -> dict[str, dict[str, float]]:
    scenarios: dict[str, dict[str, float]] = {}

    raw_runtime = subprocess.check_output(
        ["node", str(SCRIPT_DIR / "dashboard_bench.mjs"), str(iterations)],
        cwd=REPO_ROOT,
        stderr=subprocess.PIPE,
        text=True,
    )
    scenarios.update(json.loads(raw_runtime))

    dashboard_dir = REPO_ROOT / "dashboard"
    dist_dir = dashboard_dir / "dist"
    build_time_ms = 0.0

    if not skip_build or not dist_dir.exists():
        t0 = time.perf_counter()
        subprocess.run(
            ["pnpm", "--dir", str(dashboard_dir), "build"],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        build_time_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    total_raw = total_gz = asset_count = 0
    js_raw = js_gz = js_count = largest_js_raw = largest_js_gz = 0
    css_raw = css_gz = css_count = 0

    for path in sorted(dist_dir.rglob("*")):
        if not path.is_file() or path.suffix in (".gz", ".br"):
            continue
        raw = path.stat().st_size
        gz = _gzip_size(path)
        total_raw += raw
        total_gz += gz
        asset_count += 1

        if path.suffix in (".js", ".mjs"):
            js_raw += raw
            js_gz += gz
            js_count += 1
            largest_js_raw = max(largest_js_raw, raw)
            largest_js_gz = max(largest_js_gz, gz)
        elif path.suffix == ".css":
            css_raw += raw
            css_gz += gz
            css_count += 1

    index_html = dist_dir / "index.html"
    initial_raw = index_html.stat().st_size if index_html.exists() else 0
    initial_gz = _gzip_size(index_html) if index_html.exists() else 0
    initial_count = 1 if index_html.exists() else 0

    if index_html.exists():
        html_text = index_html.read_text(encoding="utf-8", errors="ignore")
        refs = set(re.findall(r'(?:src|href)="(/assets/[^"]+)"', html_text))
        for rel in sorted(refs):
            p = dist_dir / rel.lstrip("/")
            if p.is_file():
                initial_raw += p.stat().st_size
                initial_gz += _gzip_size(p)
                initial_count += 1

    scenarios.update(
        {
            "frontend_bundle_total": {
                "raw_bytes": float(total_raw),
                "gzip_bytes": float(total_gz),
                "asset_count": float(asset_count),
                "build_time_ms": float(build_time_ms),
            },
            "frontend_bundle_js": {
                "raw_bytes": float(js_raw),
                "gzip_bytes": float(js_gz),
                "chunk_count": float(js_count),
                "largest_chunk_raw_bytes": float(largest_js_raw),
                "largest_chunk_gzip_bytes": float(largest_js_gz),
            },
            "frontend_bundle_css": {
                "raw_bytes": float(css_raw),
                "gzip_bytes": float(css_gz),
                "file_count": float(css_count),
            },
            "frontend_initial_transfer": {
                "raw_bytes": float(initial_raw),
                "gzip_bytes": float(initial_gz),
                "resource_count": float(initial_count),
            },
        }
    )
    return scenarios


def _bench_subprocess_cold_start(cmd: list[str], runs: int) -> dict[str, float]:
    times_ms: list[float] = []
    for _ in range(runs):
        t0 = time.perf_counter()
        subprocess.run(
            cmd,
            cwd=REPO_ROOT,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        times_ms.append((time.perf_counter() - t0) * 1000.0)
    return summarize_ms(times_ms)


def run_cold_start_suite(iterations: int) -> dict[str, dict[str, float]]:
    runs = max(3, min(iterations, 7))
    # the collectors only need these packages at runtime, so stand-ins time our own modules
    package_stubs = (
        "import sys, types; "
        "[sys.modules.setdefault(m, types.ModuleType(m)) for m in ('aiohttp','psycopg','psycopg_pool')]; "
        "setattr(sys.modules['aiohttp'], 'ClientTimeout', lambda **k: k); "
        "setattr(sys.modules['aiohttp'], 'ClientSession', object); "
        "setattr(sys.modules['aiohttp'], 'ClientError', Exception); "
        "setattr(sys.modules['psycopg_pool'], 'AsyncConnectionPool', object); "
    )
    node_import_snippet = (
        "import { registerHooks } from 'node:module';"
        "registerHooks({ resolve(s, c, n) { return s.endsWith('?url') ? { url: 'data:text/javascript,export default \"\";', shortCircuit: true } : n(s, c); } });"
        "await Promise.all(["
        "  import('./dashboard/src/utils/busMotion.ts'),"
        "  import('./dashboard/src/utils/busShapes.ts'),"
        "  import('./dashboard/src/utils/railGeometry.ts'),"
        "]);"
    )
    return {
        "cold_start_bus_daemon": _bench_subprocess_cold_start(
            [sys.executable, "-c", package_stubs + "import bus_daemon"], runs
        ),
        "cold_start_rail_daemon": _bench_subprocess_cold_start(
            [sys.executable, "-c", package_stubs + "import daemon"], runs
        ),
        "cold_start_dashboard_utils": _bench_subprocess_cold_start(
            ["node", "--input-type=module", "-e", node_import_snippet], runs
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run irish-rail-nabber real-code dev benchmarks.")
    parser.add_argument(
        "--only",
        default="api,daemon,db,frontend,cold_start",
        help="Comma-separated suites to run: api,daemon,db,frontend,cold_start",
    )
    parser.add_argument("--iterations", type=int, default=20, help="Iterations per scenario")
    parser.add_argument("--tag", default="default", help="Variant/tag label stored in JSON output")
    parser.add_argument("--api-url", default=os.environ.get("BENCH_API_URL"), help="Live API base URL")
    parser.add_argument("--db-url", default=os.environ.get("BENCH_DB_URL"), help="PostgreSQL URL")
    parser.add_argument(
        "--no-docker-db",
        action="store_true",
        help="Skip spinning up a throwaway Docker Postgres container when --db-url is unset",
    )
    parser.add_argument(
        "--upstream",
        action="store_true",
        help="Also probe live upstream api.irishrail.ie endpoints",
    )
    parser.add_argument(
        "--skip-build",
        action="store_true",
        help="Reuse existing dashboard/dist instead of running pnpm build",
    )
    parser.add_argument("--out", required=True, help="Path to write JSON output")
    args = parser.parse_args()

    suites = {s.strip().lower() for s in args.only.split(",") if s.strip()}
    commit, branch, dirty = git_info()
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    load1_start = load1()
    notes: list[str] = []

    scenarios: dict[str, dict[str, float]] = {}

    if "api" in suites:
        scenarios.update(run_api_suite(args.iterations, args.api_url, args.upstream))
    if "daemon" in suites:
        scenarios.update(run_daemon_suite(args.iterations, summarize_ms))
    if "db" in suites:
        scenarios.update(
            run_db_suite(REPO_ROOT, args.iterations, args.db_url, not args.no_docker_db, notes, summarize_ms)
        )
    if "frontend" in suites:
        scenarios.update(run_frontend_suite(args.iterations, args.skip_build))
    if "cold_start" in suites:
        scenarios.update(run_cold_start_suite(args.iterations))

    load1_end = load1()
    result = {
        "commit": commit,
        "branch": branch,
        "dirty": dirty,
        "variant": args.tag,
        "tag": args.tag,
        "timestamp": timestamp,
        "host": {
            "cores": os.cpu_count() or 1,
            "load1_start": load1_start,
            "load1_end": load1_end,
            "kernel": platform.release(),
            "runtime": runtime_summary(),
        },
        "notes": notes,
        "scenarios": scenarios,
    }

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
