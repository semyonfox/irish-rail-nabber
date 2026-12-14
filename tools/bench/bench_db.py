"""Real PostgreSQL / TimescaleDB EXPLAIN ANALYZE benchmark suite."""

from __future__ import annotations

import json
import os
import re
import shutil
import statistics
import subprocess
import time
from pathlib import Path
from typing import Callable


def _run_pg_explain(
    db_url: str,
    sql: str,
    iterations: int,
    summarize_ms: Callable[[list[float]], dict[str, float]],
) -> dict[str, float]:
    times_ms: list[float] = []
    planning_ms: list[float] = []
    execution_ms: list[float] = []
    wrapped = f"BEGIN READ ONLY;\nEXPLAIN (ANALYZE, FORMAT JSON) {sql};\nROLLBACK;\n"
    subprocess.run(
        ["psql", db_url, "-q", "-At", "-X", "-v", "ON_ERROR_STOP=1"],
        input=wrapped,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    for _ in range(iterations):
        t0 = time.perf_counter()
        out = subprocess.check_output(
            ["psql", db_url, "-q", "-At", "-X", "-v", "ON_ERROR_STOP=1"],
            input=wrapped,
            stderr=subprocess.PIPE,
            text=True,
        )
        times_ms.append((time.perf_counter() - t0) * 1000.0)
        match = re.search(r"(\[\s*\{.*\}\s*\])", out, re.S)
        if match:
            plan = json.loads(match.group(1))[0]
            planning_ms.append(float(plan.get("Planning Time", 0.0)))
            execution_ms.append(float(plan.get("Execution Time", 0.0)))
    m = summarize_ms(times_ms)
    if planning_ms:
        m["planning_p50_ms"] = round(statistics.median(planning_ms), 3)
    if execution_ms:
        m["execution_p50_ms"] = round(statistics.median(execution_ms), 3)
    m["db_queries_per_req"] = 1.0
    return m


def _pick_local_pg_image() -> tuple[str | None, bool]:
    override = os.environ.get("BENCH_PG_IMAGE")
    if override:
        return override, ("timescale" in override.lower())
    try:
        out = subprocess.check_output(
            ["docker", "images", "--format", "{{.Repository}}:{{.Tag}}"],
            stderr=subprocess.DEVNULL,
            text=True,
        )
        images = [line.strip() for line in out.splitlines() if line.strip() and "<none>" not in line]
    except Exception:
        return None, False

    for img in images:
        if img.startswith("timescale/timescaledb:"):
            return img, True
    for img in images:
        if img.startswith("postgres:"):
            return img, False
    return None, False


def _start_throwaway_pg(repo_root: Path, notes: list[str]) -> tuple[str | None, str | None]:
    if not shutil.which("docker") or not shutil.which("psql"):
        notes.append("db: skipped (docker or psql not installed and no --db-url provided)")
        return None, None

    try:
        subprocess.run(
            ["docker", "info"],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
    except Exception:
        notes.append("db: skipped (Docker daemon unavailable and no --db-url provided)")
        return None, None

    image, is_timescale = _pick_local_pg_image()
    if not image:
        notes.append(
            "db: skipped (no cached timescale/timescaledb or postgres Docker image; set BENCH_PG_IMAGE or --db-url)"
        )
        return None, None

    cname = f"irish-rail-bench-pg-{os.getpid()}"
    try:
        subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--rm",
                "--name",
                cname,
                "-e",
                "POSTGRES_USER=bench",
                "-e",
                "POSTGRES_PASSWORD=bench",
                "-e",
                "POSTGRES_DB=bench",
                "-p",
                "127.0.0.1:0:5432",
                image,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        port_out = subprocess.check_output(
            ["docker", "port", cname, "5432/tcp"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        host_port = port_out.splitlines()[0].rsplit(":", 1)[1]
        db_url = f"postgresql://bench:bench@127.0.0.1:{host_port}/bench"

        ready = False
        for _ in range(50):
            res = subprocess.run(
                ["psql", db_url, "-c", "SELECT 1"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if res.returncode == 0:
                ready = True
                break
            time.sleep(0.5)

        if not ready:
            subprocess.run(["docker", "rm", "-f", cname], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            notes.append(f"db: skipped (throwaway {image} container did not become ready in time)")
            return None, None

        if is_timescale:
            subprocess.run(
                ["psql", db_url, "-v", "ON_ERROR_STOP=1", "-f", str(repo_root / "schema.sql")],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
            )
            for mig in sorted((repo_root / "migrations").glob("*.sql")):
                subprocess.run(
                    ["psql", db_url, "-v", "ON_ERROR_STOP=1", "-f", str(mig)],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    text=True,
                )
        else:
            schema_sql = (repo_root / "schema.sql").read_text(encoding="utf-8")
            filtered_lines = [
                line
                for line in schema_sql.splitlines()
                if not any(
                    tok in line.lower()
                    for tok in ("timescaledb", "create_hypertable", "add_compression_policy")
                )
            ]
            clean_sql = re.sub(
                r"ALTER TABLE\s+\w+\s+SET\s*\([^;]*\);", "", "\n".join(filtered_lines), flags=re.S
            )
            subprocess.run(
                ["psql", db_url, "-v", "ON_ERROR_STOP=1"],
                input=clean_sql,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
            )
            subprocess.run(
                ["psql", db_url, "-v", "ON_ERROR_STOP=1", "-f", str(repo_root / "migrations" / "011_bus_gtfs.sql")],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
            )

        seed_sql = """
        INSERT INTO stations (station_code, station_id, station_desc, station_type, is_dart, latitude, longitude)
        SELECT
            CASE WHEN g = 1 THEN 'CNLLY' ELSE 'ST' || lpad(g::text, 3, '0') END,
            'SID' || g::text,
            'Station ' || g::text,
            'D',
            (g % 3 = 0),
            53.20 + (g % 50) * 0.005,
            -6.35 + (g % 50) * 0.005
        FROM generate_series(1, 120) AS g
        ON CONFLICT DO NOTHING;

        INSERT INTO train_snapshots (train_code, train_status, latitude, longitude, train_date, direction, public_message, train_type, fetched_at)
        SELECT
            'E' || (100 + (g % 80))::text,
            'R',
            53.30 + (g % 80) * 0.001,
            -6.26 + (g % 80) * 0.001,
            CURRENT_DATE,
            CASE WHEN g % 2 = 0 THEN 'Northbound' ELSE 'Southbound' END,
            'On time',
            'D',
            NOW() - ((g % 900) || ' seconds')::interval
        FROM generate_series(1, 10000) AS g;

        INSERT INTO station_events (train_code, station_code, train_date, origin, destination, train_type, direction, status, late_minutes, due_in, fetched_at)
        SELECT
            'E' || (100 + (g % 80))::text,
            CASE WHEN g % 40 = 0 THEN 'CNLLY' ELSE 'ST' || lpad(((g % 119) + 2)::text, 3, '0') END,
            CURRENT_DATE,
            'Bray',
            'Howth',
            'DART',
            CASE WHEN g % 2 = 0 THEN 'Northbound' ELSE 'Southbound' END,
            'En Route',
            (g % 8) - 1,
            (g % 45),
            NOW() - ((g % 1800) || ' seconds')::interval
        FROM generate_series(1, 12000) AS g;

        INSERT INTO transit_feed_versions (source, content_sha256, downloaded_at, imported_at, is_active)
        VALUES ('nta_gtfs', 'bench-seed-v1', NOW(), NOW(), true)
        ON CONFLICT DO NOTHING;

        INSERT INTO bus_vehicle_positions (
            feed_version_id, vehicle_instance_key, vehicle_id, trip_instance_key,
            trip_id, route_id, schedule_relationship, latitude, longitude,
            update_hash, fetched_at, last_seen_at
        )
        SELECT
            (SELECT id FROM transit_feed_versions ORDER BY id DESC LIMIT 1),
            'vk-' || g::text,
            'bus-' || g::text,
            'tk-' || (g % 400)::text,
            'trip-' || (g % 400)::text,
            'route-' || (g % 45)::text,
            'SCHEDULED',
            53.30 + (g % 200) * 0.001,
            -6.30 + (g % 200) * 0.001,
            md5(g::text),
            NOW() - ((g % 600) || ' seconds')::interval,
            NOW() - ((g % 300) || ' seconds')::interval
        FROM generate_series(1, 2000) AS g
        ON CONFLICT DO NOTHING;

        ANALYZE;
        """
        subprocess.run(
            ["psql", db_url, "-v", "ON_ERROR_STOP=1"],
            input=seed_sql,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        notes.append(
            f"db: ran against throwaway Docker container ({image}) with real schema.sql + migrations"
        )
        return db_url, cname
    except subprocess.CalledProcessError as exc:
        subprocess.run(["docker", "rm", "-f", cname], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        detail = (exc.stderr or str(exc)).strip().splitlines()[-1] if (exc.stderr or str(exc)) else str(exc)
        notes.append(f"db: skipped (throwaway Postgres setup failed: {detail})")
        return None, None
    except Exception as exc:
        subprocess.run(["docker", "rm", "-f", cname], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        notes.append(f"db: skipped (throwaway Postgres setup failed: {exc})")
        return None, None


def run_db_suite(
    repo_root: Path,
    iterations: int,
    db_url: str | None,
    use_docker_db: bool,
    notes: list[str],
    summarize_ms: Callable[[list[float]], dict[str, float]],
) -> dict[str, dict[str, float]]:
    container_name: str | None = None
    active_url = db_url
    if not active_url:
        if not use_docker_db:
            notes.append("db: skipped (--no-docker-db set and no --db-url provided)")
            return {}
        active_url, container_name = _start_throwaway_pg(repo_root, notes)
        if not active_url:
            return {}

    pg_queries = {
        "db_pg_rail_live_trains": (
            "SELECT DISTINCT ON (train_code) train_code, train_status, latitude, longitude, fetched_at "
            "FROM train_snapshots WHERE fetched_at >= NOW() - INTERVAL '15 minutes' "
            "ORDER BY train_code, fetched_at DESC LIMIT 100"
        ),
        "db_pg_station_board": (
            "SELECT train_code, destination, due_in, late_minutes, fetched_at "
            "FROM station_events WHERE station_code = 'CNLLY' "
            "AND fetched_at >= NOW() - INTERVAL '30 minutes' "
            "ORDER BY fetched_at DESC LIMIT 30"
        ),
        "db_pg_bus_live_vehicles": (
            "SELECT vehicle_instance_key, route_id, latitude, longitude, fetched_at "
            "FROM bus_vehicle_positions WHERE fetched_at >= NOW() - INTERVAL '10 minutes' "
            "ORDER BY fetched_at DESC LIMIT 200"
        ),
    }
    pg_iters = max(5, min(iterations, 15))
    scenarios: dict[str, dict[str, float]] = {}
    try:
        for name, sql in pg_queries.items():
            try:
                scenarios[name] = _run_pg_explain(active_url, sql, pg_iters, summarize_ms)
            except Exception:
                scenarios[name] = {
                    "min_ms": 0.0,
                    "p50_ms": 0.0,
                    "p95_ms": 0.0,
                    "max_ms": 0.0,
                    "mean_ms": 0.0,
                    "n": 0,
                    "errors": 1.0,
                }
    finally:
        if container_name:
            subprocess.run(
                ["docker", "rm", "-f", container_name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
    return scenarios
