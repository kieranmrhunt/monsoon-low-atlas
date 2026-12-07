"""Audit archived WeatherNext 2 initializations before member-sharded backfill."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .forecast_core import atomic_write_json, iso_z, manifest_entry_horizon_hours, utc_now
from .sources import WeatherNext2Adapter
from .update import read_manifest


def cycles_between(start: datetime, end: datetime) -> list[datetime]:
    if end < start or start.hour % 6 or end.hour % 6:
        raise ValueError("WeatherNext 2 requires ordered six-hourly initialization dates")
    cycles = []
    cycle = start
    while cycle <= end:
        cycles.append(cycle)
        cycle += timedelta(hours=6)
    return cycles


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--jobs", type=Path, required=True)
    parser.add_argument("--start", required=True, help="YYYYMMDDHH")
    parser.add_argument("--end", required=True, help="YYYYMMDDHH")
    parser.add_argument("--workers", type=int, default=12)
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("workers must be positive")
    start = datetime.strptime(args.start, "%Y%m%d%H").replace(tzinfo=UTC)
    end = datetime.strptime(args.end, "%Y%m%d%H").replace(tzinfo=UTC)
    cycles = cycles_between(start, end)
    manifest = read_manifest(args.manifest)
    published = {
        str(item.get("cycle")): item for item in manifest.get("archive", [])
        if item.get("model") == "weathernext2"
    }
    adapter = WeatherNext2Adapter(workers=1)
    # Published cycles already passed the full 64-member tracker and need no
    # additional remote marker read. For missing cycles, never infer source
    # presence merely from an allocated date in a catalogue.
    def ready(cycle: datetime) -> bool:
        key = cycle.strftime("%Y%m%d%H")
        old = published.get(key, {})
        if int(old.get("members_available") or 0) >= 64 and manifest_entry_horizon_hours(old) >= 360:
            return True
        return adapter.cycle_complete(cycle, 360)

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        source_flags = list(pool.map(ready, cycles))
    rows = []
    pending = []
    missing = []
    for cycle, source_ok in zip(cycles, source_flags):
        key = cycle.strftime("%Y%m%d%H")
        if not source_ok:
            missing.append(key)
            continue
        row = {"model": "weathernext2", "cycle": key, "cycle_utc": iso_z(cycle),
               "horizon_hours": 360, "members_expected": 64}
        rows.append(row)
        old = published.get(key, {})
        if int(old.get("members_available") or 0) < 64 or manifest_entry_horizon_hours(old) < 360:
            pending.append(row)
    plan = {"schema": "mla-weathernext2-archive-plan-v1", "generated_utc": iso_z(utc_now()),
            "model": "weathernext2", "start_utc": iso_z(start), "end_utc": iso_z(end),
            "candidate_cycles": len(cycles), "source_complete_cycles": len(rows),
            "source_missing_cycles": missing, "cycles": rows, "pending_cycles": pending,
            "selection_policy": "every complete six-hourly initialization with all 64 derived-track members"}
    atomic_write_json(args.output, plan)
    args.jobs.parent.mkdir(parents=True, exist_ok=True)
    args.jobs.write_text("".join(f"{row['cycle']}\n" for row in pending), encoding="utf-8")
    print(f"WeatherNext 2: {len(rows)} source-complete, {len(missing)} absent, {len(pending)} pending")


if __name__ == "__main__":
    main()
