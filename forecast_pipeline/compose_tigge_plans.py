"""Combine existing TIGGE work with a priority backlog for one safe ECDS pump."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .forecast_core import atomic_write_json, iso_z, utc_now


def compose(priority: dict, existing: dict, focus_keys: list[tuple[str, str]] = ()) -> dict:
    if priority.get("schema") != "mla-forecast-tigge-plan-v1" or existing.get("schema") != "mla-forecast-tigge-plan-v1":
        raise ValueError("both inputs must be TIGGE plans")
    priority_items = {
        (str(item["model"]), str(item["cycle"])): item for item in priority["cycles"]
    }
    if any(key not in priority_items for key in focus_keys):
        raise ValueError("focused TIGGE cycle is absent from the priority plan")
    ordered: list[dict] = []
    by_key: dict[tuple[str, str], dict] = {}
    for items in ([priority_items[key] for key in focus_keys], priority["cycles"], existing["cycles"]):
        for item in items:
            key = str(item["model"]), str(item["cycle"])
            previous = by_key.get(key)
            if previous is not None:
                axis = ("first_step_hours", "horizon_hours", "valid_time_count")
                if any(previous.get(field) != item.get(field) for field in axis):
                    raise ValueError(f"conflicting TIGGE lead axis: {key}")
                continue
            by_key[key] = item
            ordered.append(dict(item))
    for rank, item in enumerate(ordered):
        item["priority_rank"] = rank
    return {
        "schema": "mla-forecast-tigge-plan-v1",
        "manifest_key": "tigge_priority_2026_recovery",
        "generated_utc": iso_z(utc_now()),
        "selection_policy": "priority JJAS 2026 cycles, then existing India-priority TIGGE backlog",
        "models": sorted(set(priority["models"]) | set(existing["models"])),
        "requested_start_utc": min(priority["requested_start_utc"], existing["requested_start_utc"]),
        "requested_end_utc": max(priority["requested_end_utc"], existing["requested_end_utc"]),
        "source_plans": [priority.get("manifest_key"), existing.get("manifest_key")],
        "cycles": ordered,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--priority", type=Path, required=True)
    parser.add_argument("--existing", type=Path, required=True)
    parser.add_argument("--focus-jobs", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    priority = json.loads(args.priority.read_text(encoding="utf-8"))
    existing = json.loads(args.existing.read_text(encoding="utf-8"))
    focus_keys = []
    if args.focus_jobs:
        for line in args.focus_jobs.read_text(encoding="utf-8").splitlines():
            fields = line.split("\t")
            if len(fields) < 3:
                raise ValueError(f"invalid TIGGE focus row: {line!r}")
            focus_keys.append((fields[1], fields[2]))
    atomic_write_json(args.output, compose(priority, existing, focus_keys))


if __name__ == "__main__":
    main()
