"""Rank unsent monsoon forecasts by their lead time to ERA5 genesis."""

from __future__ import annotations

import argparse
import copy
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .forecast_core import atomic_write_json, cycle_id, iso_z, utc_now


def jjas_genesis(catalogue: Path, year: int) -> dict[int, datetime]:
    import pyarrow.parquet as pq

    # Take the first position over the entire catalogue before selecting dates.
    table = pq.read_table(catalogue, columns=["track_id", "time"])
    starts = table.group_by("track_id").aggregate([("time", "min")])
    events = {}
    for row in starts.to_pylist():
        start = row["time_min"]
        if start.tzinfo is None:
            start = start.replace(tzinfo=UTC)
        start = start.astimezone(UTC)
        if start.year == year and 6 <= start.month <= 9:
            events[int(row["track_id"])] = start
    if not events:
        raise ValueError(f"No June–September genesis dates for {year}")
    return events


def rank_genesis(plan: dict, events: dict[int, datetime], year: int, protected: set[tuple[str, str]]) -> dict:
    """Keep array indices, completed work and historical ranks unchanged."""
    if plan.get("schema") != "mla-forecast-tigge-plan-v1" or not events:
        raise ValueError("A combined TIGGE plan and genesis times are required")
    result = copy.deepcopy(plan)
    cycles = result["cycles"]
    if len({(item["model"], item["cycle"]) for item in cycles}) != len(cycles):
        raise ValueError("Duplicate TIGGE model cycle")
    if {item.get("priority_rank") for item in cycles} != set(range(len(cycles))):
        raise ValueError("Expected a distinct priority rank for every planned cycle")

    candidates = sorted(
        (item for item in cycles if f"{year}060100" <= item["cycle"] <= f"{year}093012"
         and (item["model"], item["cycle"]) not in protected),
        key=lambda item: item["priority_rank"],
    )
    # First cover every system at the last synoptic time before genesis.
    # Then work backwards to three days before genesis, followed by the
    # first three days of each system. Reuse overlapping cycles only once.
    windows: dict[str, list[str]] = {}
    starts = sorted(events.items(), key=lambda pair: (pair[1], pair[0]))
    for shift in (0, -12, -24, -36, -48, -60, -72, 12, 24, 36, 48, 60, 72):
        for track, start in starts:
            anchor = start.replace(hour=start.hour // 12 * 12, minute=0, second=0, microsecond=0)
            key = cycle_id(anchor + timedelta(hours=shift))
            windows.setdefault(key, []).append(f"ERA5 {track}")
    order = {cycle: rank for rank, cycle in enumerate(windows)}
    ranks = [item["priority_rank"] for item in candidates]
    candidates.sort(key=lambda item: order.get(item["cycle"], len(order)))
    for rank, item in zip(ranks, candidates):
        item["priority_rank"] = rank
        if item["cycle"] in windows:
            item["priority_cases"] = list(dict.fromkeys([*item.get("priority_cases", []), *windows[item["cycle"]]]))
    result.update(
        generated_utc=iso_z(utc_now()),
        selection_policy=(
            f"JJAS {year} ERA5 genesis, then earlier and later cycles within 72 h of each "
            "synoptic anchor, remaining JJAS cycles, then the existing TIGGE backlog."
        ),
        genesis_utc={str(track): iso_z(start) for track, start in starts},
    )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--catalogue", type=Path, required=True, help="Full hourly ERA5 Parquet catalogue")
    parser.add_argument("--year", type=int, required=True)
    parser.add_argument("--run-root", type=Path, required=True)
    parser.add_argument("--public-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--pair-trial", nargs=2, metavar=("MODEL", "YYYYMMDD"),
                        help="Try the two runs of one unattempted model day in a single ECDS retrieval")
    parser.add_argument("--batch-days", type=int, choices=(0, 1, 2, 4),
                        help="Maximum consecutive JJAS days per request after the trial passes (0 disables)")
    args = parser.parse_args()
    events = jjas_genesis(args.catalogue, args.year)
    plan = json.loads(args.plan.read_text())
    protected = set()
    for path, field in (
        (args.public_root / "manifest.json", "tigge_archive"),
        (args.run_root / "ecds-submit-state.json", "attempts"),
        (args.run_root / "ecds-recovery.json", "records"),
    ):
        protected.update((item["model"], item["cycle"]) for item in json.loads(path.read_text())[field])
    result = rank_genesis(plan, events, args.year, protected)
    result["genesis_catalogue"] = args.catalogue.name
    if args.pair_trial:
        model, date = args.pair_trial
        keys = {(model, date + hour) for hour in ("00", "12")}
        pair = [item for item in result["cycles"] if (item["model"], item["cycle"]) in keys]
        if len(pair) != 2 or protected & keys or not f"{args.year}0601" <= date <= f"{args.year}0930":
            parser.error("Both cycles must be unattempted and in the selected JJAS plan")
        if len({(item.get("first_step_hours", 0), item["horizon_hours"]) for item in pair}) != 1:
            parser.error("Both cycles must have the same lead times")
        result["pair_trial"] = {"model": model, "date": date}
    if args.batch_days is not None:
        if args.batch_days and not result.get("pair_trial", {}).get("date", "").startswith(str(args.year)):
            parser.error("Set a pair trial in the selected season before enabling batches")
        result["batch_days"] = args.batch_days
    if args.plan.resolve() == args.output.resolve():
        backup = args.plan.with_name(f"plan-before-genesis-{utc_now():%Y%m%dT%H%M%S%fZ}.json")
        atomic_write_json(backup, plan)
        print(f"Original plan saved to {backup}")
    atomic_write_json(args.output, result)
    print(f"Ranked {len(events)} genesis events. Kept all {len(plan['cycles'])} planned cycles.")


if __name__ == "__main__":
    main()
