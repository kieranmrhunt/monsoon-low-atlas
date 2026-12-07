#!/usr/bin/env python3
"""Advance the IMDAA RDS backfill while keeping a bounded remote queue."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .ncmrwf import (
    RDSClient,
    RDSUnavailable,
    download_completed,
    plan_requests,
    plan_surface_pressure_repairs,
    read_ledger,
    refresh_status,
    submit_requests,
)


ACTIVE_STATUSES = {"pending", "queued", "running", "processing", "submitted", "created"}
SUCCESS_STATUSES = {"completed", "complete", "ready", "success", "succeeded"}


def is_canary(record: dict[str, Any]) -> bool:
    days = record.get("days")
    return isinstance(days, list) and 0 < len(days) < 20


def pump(
    ledger_path: Path,
    output_root: Path,
    *,
    maximum_active: int,
    client: RDSClient | None = None,
) -> dict[str, Any]:
    # One authenticated session is enough for status, download and submission.
    # The old pump logged in three times per invocation, tripling exposure to
    # the currently intermittent RDS login endpoint.
    client = client or RDSClient.login()
    statuses = refresh_status(ledger_path, client=client)
    downloaded = download_completed(
        ledger_path, output_root, maximum=maximum_active, client=client
    )
    ledger = read_ledger(ledger_path)
    canaries = [record for record in ledger["requests"].values() if is_canary(record)]
    canary_ready = len(canaries) >= 2 and all(record.get("sha256") for record in canaries)
    result: dict[str, Any] = {
        "remote_statuses": statuses,
        "downloaded": downloaded,
        "canary_ready": canary_ready,
        "submitted": 0,
        "submitted_surface_pressure_repairs": 0,
    }
    if not canary_ready:
        result["state"] = "waiting_for_canary"
        return result

    active = sum(
        str(record.get("status", "unknown")).lower() in ACTIVE_STATUSES
        for record in ledger["requests"].values()
    )
    awaiting_download = sum(
        str(record.get("status", "unknown")).lower() in SUCCESS_STATUSES
        and not record.get("sha256")
        for record in ledger["requests"].values()
    )
    # Completed-but-undownloaded ZIPs still consume local throughput. Without
    # this guard, transient transfer failures create an unbounded RDS backlog.
    available = max(0, maximum_active - active - awaiting_download)
    if available:
        repairs = list(plan_surface_pressure_repairs(ledger))
        if repairs:
            # Keep the main backfill moving while recovering the surface
            # pressure omitted from already downloaded legacy requests.
            repair_slots = min(len(repairs), max(1, available // 3))
            result["submitted_surface_pressure_repairs"] = submit_requests(
                ledger_path, repairs, maximum=repair_slots, client=client
            )
            available -= result["submitted_surface_pressure_repairs"]
    if available:
        result["submitted"] = submit_requests(
            ledger_path,
            plan_requests(1979, 1, 2020, 12),
            maximum=available,
            client=client,
        )
    result["state"] = (
        "backfill_active"
        if active or result["submitted"] or result["submitted_surface_pressure_repairs"]
        else "requests_complete"
    )
    result["active_before_submit"] = active
    result["awaiting_download"] = awaiting_download
    result["queue_capacity"] = maximum_active
    return result


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--maximum-active", type=int, default=8)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.maximum_active < 1:
        raise ValueError("--maximum-active must be positive")
    try:
        result = pump(
            args.ledger, args.output_root, maximum_active=args.maximum_active
        )
    except RDSUnavailable as error:
        # The hourly cron is the retry scheduler. Record a concise source state
        # and return cleanly rather than emitting a traceback for a remote
        # routing/service outage.
        result = {"state": "source_unavailable", "message": str(error)}
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
