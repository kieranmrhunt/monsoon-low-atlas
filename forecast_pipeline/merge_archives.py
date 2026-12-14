#!/usr/bin/env python3
"""Merge validated public forecast archive cycles."""

from __future__ import annotations

import argparse
import gzip
import json
import os
import shutil
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from .archive import AtlasVerifier, archive_manifest_entry
from .forecast_core import (
    ARCHIVE_CLIENT_MANIFEST,
    LATEST_CLIENT_MANIFEST,
    compact_track_payload,
    atomic_write_json,
    atomic_write_json_gz,
    iso_z,
    ManifestLock,
    manifest_entry_horizon_hours,
    publish_client_manifests,
    utc_now,
)
from .update import read_manifest, replace_archive_entry
from .sources import MODEL_DEFINITIONS
from .tigge_inputs import preserve_staging


def staging_parent(target: Path) -> Path:
    """Prefer private runtime storage on the publication filesystem."""
    target = target.resolve()
    runtime = os.environ.get("LPS_FORECAST_RUNTIME_ROOT")
    if runtime:
        root = Path(runtime).resolve()
        if (not root.is_relative_to(target) and root.is_dir()
                and root.stat().st_dev == target.stat().st_dev and os.access(root, os.W_OK | os.X_OK)):
            return root
    return target.parent


def publish_staged(target: Path, staging: Path, files: list[str]) -> None:
    """Install validated cycles and indexes. Restore replaced files on failure."""
    previous = staging.parent / "previous"
    installed = []
    for directory in {(target / name).parent for name in files}:
        directory.mkdir(parents=True, exist_ok=True)
        directory.chmod(directory.stat().st_mode | 0o055)
    for name in files:
        path = target / name
        if path.exists():
            backup = previous / name
            backup.parent.mkdir(parents=True, exist_ok=True)
            os.link(path, backup)
    try:
        for name in files:
            os.replace(staging / name, target / name)
            installed.append(name)
    except BaseException:
        for name in reversed(installed):
            if (previous / name).exists():
                os.replace(previous / name, target / name)
            else:
                (target / name).unlink()
        raise


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument("--run-root", type=Path)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--cleanup", action="store_true")
    parser.add_argument(
        "--allow-incomplete",
        action="store_true",
        help="publish available cases without treating a still-running plan as a job failure",
    )
    parser.add_argument(
        "--nonblocking-lock",
        action="store_true",
        help="leave validated staging in place and exit successfully when another publisher owns the target lock",
    )
    parser.add_argument("--collection", choices=("archive", "tigge"), default="archive")
    parser.add_argument("sources", nargs="*", type=Path)
    return parser.parse_args()


def archive_entry_improves(
    existing: dict | None,
    candidate: dict,
    target_exists: bool,
) -> bool:
    """Prefer longer coverage, more members or a same-length weather-enriched payload."""

    if existing is None or not target_exists:
        return True
    existing_horizon = manifest_entry_horizon_hours(existing)
    candidate_horizon = manifest_entry_horizon_hours(candidate)
    if candidate_horizon > existing_horizon:
        return True
    existing_weather = set(existing.get("weather_fields", []))
    candidate_weather = set(candidate.get("weather_fields", []))
    if (candidate_horizon == existing_horizon
            and int(candidate.get("members_available") or 0) > int(existing.get("members_available") or 0)
            and existing_weather <= candidate_weather):
        return True
    return (
        candidate_horizon >= existing_horizon
        and candidate_weather > existing_weather
        and int(candidate.get("members_available") or 0) >= int(existing.get("members_available") or 0)
    )


def main() -> None:
    args = parse_args()
    sources = list(args.sources)
    if args.run_root:
        sources.extend(path.parent for path in sorted(args.run_root.glob("*/manifest.json")))
    sources = sorted(set(path.resolve() for path in sources))
    if not sources:
        raise RuntimeError("No completed archive source manifests were found")
    source_manifests = [read_manifest(source / "manifest.json") for source in sources]
    collection_key = "tigge_archive" if args.collection == "tigge" else "archive"
    target_path = args.target / "manifest.json"
    args.target.mkdir(parents=True, exist_ok=True)
    try:
        lock = ManifestLock(args.target, blocking=not args.nonblocking_lock)
        lock.acquire()
    except BlockingIOError:
        print(
            f"Another archive publisher is active; retained {len(sources)} validated staging source(s)"
        )
        return
    with lock, TemporaryDirectory(prefix=".mla-merge-", dir=staging_parent(args.target)) as private:
        # The JSON writers make their output directories readable. Keep a
        # separate mode-0700 parent outside the public archive.
        staging = Path(private) / "new"
        staged: dict[tuple[str, str], tuple[str, str]] = {}
        indexes = [LATEST_CLIENT_MANIFEST, ARCHIVE_CLIENT_MANIFEST, target_path.name]
        if target_path.exists():
            manifest = read_manifest(target_path)
        else:
            manifest = dict(source_manifests[0])
            manifest["latest"] = {}
            manifest["attempts"] = {}
            manifest["archive"] = []
            manifest["tigge_archive"] = []

        existing_entries = {
            (str(item.get("model", "")), str(item.get("cycle", ""))): item
            for item in manifest.get(collection_key, [])
        }
        merged: list[str] = []
        verifier = None
        active_end = manifest.get("catalogue_verification", {}).get("coverage_end", "")
        for source_root, source_manifest in zip(sources, source_manifests, strict=True):
            for entry in source_manifest.get(collection_key, []):
                relative = str(entry["url"])
                tracks_relative = str(entry.get("tracks_url") or relative)
                for name in (relative, tracks_relative):
                    path = Path(name)
                    if not path.parts or path.is_absolute() or ".." in path.parts or str(path) in indexes:
                        raise ValueError(f"Invalid archive path {name}")
                with gzip.open(source_root / relative, "rt", encoding="utf-8") as stream:
                    payload = json.load(stream)
                if payload.get("schema") != "mla-forecast-archive-cycle-v1":
                    raise ValueError(f"{source_root / relative} is not a public archive cycle")
                if "tracking_qa" in payload:
                    raise ValueError(f"{source_root / relative} contains internal tracking QA")
                if args.collection == "tigge" and "weather" in payload:
                    raise ValueError(f"{source_root / relative} contains weather forbidden from TIGGE")
                if not payload.get("archive_coverage", {}).get("complete_valid_time_axis"):
                    raise ValueError(f"{source_root / relative} does not certify its complete valid-time axis")
                entry_key = (str(entry.get("model", "")), str(entry.get("cycle", "")))
                existing = existing_entries.get(entry_key)
                target_exists = entry_key in staged or bool(
                    existing
                    and (args.target / str(existing.get("url", ""))).exists()
                )
                if archive_entry_improves(existing, entry, target_exists):
                    # A job may have started before a new ERA5 catalogue was deployed.
                    verification = payload.get("verification", {})
                    if (verification.get("status") == "pending_catalogue_extension"
                            and entry["valid_end_utc"] <= active_end):
                        if verifier is None:
                            assets = Path(__file__).resolve().parents[1] / "assets"
                            build = json.loads((assets / "atlas-build-manifest.json").read_text())
                            verifier = AtlasVerifier(assets / build["core"])
                        if verifier.coverage_end < active_end:
                            raise RuntimeError("Local ERA5 catalogue predates the public archive")
                        payload["verification"] = verifier.verification(payload)
                        if payload["verification"]["status"] == "pending_catalogue_extension":
                            raise ValueError(f"Lead axis differs from the index for {relative}")
                        entry = archive_manifest_entry(payload, relative, tracks_relative)
                    atomic_write_json_gz(staging / relative, payload)
                    if tracks_relative != relative:
                        atomic_write_json_gz(staging / tracks_relative, compact_track_payload(payload))
                    staged[entry_key] = (relative, tracks_relative)
                    manifest[collection_key] = replace_archive_entry(
                        manifest.setdefault(collection_key, []), entry
                    )
                    existing_entries[entry_key] = entry
                merged.append(f"{entry['model']}:{entry['cycle']}")

        for key in (
            "schema", "schedule", "weather_archive_policy", "forecast_horizon_policy",
            "catalogue_verification", "source_notes",
        ):
            if key == "catalogue_verification" and source_manifests[0].get(key, {}).get("coverage_end", "") < active_end:
                continue
            if key in source_manifests[0]:
                manifest[key] = source_manifests[0][key]
        # A long-running old backfill must not remove newly enabled model
        # definitions when it eventually publishes its staging manifest.
        manifest["models"] = [asdict(value) for value in MODEL_DEFINITIONS.values()]
        manifest["generated_utc"] = iso_z(utc_now())
        horizon_groups: dict[str, set[int]] = {}
        for entry in manifest.get(collection_key, []):
            horizon_groups.setdefault(str(entry.get("model", "")), set()).add(
                manifest_entry_horizon_hours(entry)
            )
        manifest[f"{collection_key}_horizons_hours"] = {
            model: sorted(values) for model, values in sorted(horizon_groups.items()) if model
        }
        seed_key = "tigge_seed" if args.collection == "tigge" else "archive_seed"
        previous_cases = manifest.get(seed_key, {}).get("cases", [])
        manifest[seed_key] = {
            "merged_utc": manifest["generated_utc"],
            "cases": sorted(set(previous_cases) | set(merged)),
            "policy": (
                "complete valid-time axes, all published tracks and ensemble-mean weather; internal QA omitted"
                if args.collection == "archive"
                else "complete valid-time axes and all published tracks; weather and internal QA omitted"
            ),
        }
        complete = True
        if args.plan:
            task = json.loads(args.plan.read_text(encoding="utf-8"))
            plan = task.get("coverage_plan", task)
            requested = {f"{row['model']}:{row['cycle']}" for row in task["cycles"]}
            required_weather = set(plan.get("required_weather_fields", []))
            planned = {
                f"{item['model']}:{item['cycle']}": (
                    int(item.get("horizon_hours", 0)),
                    int(item.get("first_step_hours", 0)),
                )
                for item in plan["cycles"]
            }
            if not requested.issubset(planned):
                raise ValueError("Retry cycles are outside the original forecast inventory")
            available = {}
            available_weather = {}
            partial = set()
            for item in manifest.get(collection_key, []):
                cycle_time = datetime.fromisoformat(str(item["cycle_utc"]).replace("Z", "+00:00"))
                valid_start = datetime.fromisoformat(
                    str(item.get("valid_start_utc", item["cycle_utc"])).replace("Z", "+00:00")
                )
                key = f"{item.get('model')}:{item.get('cycle')}"
                available[key] = (
                    manifest_entry_horizon_hours(item),
                    int(round((valid_start - cycle_time).total_seconds() / 3600)),
                )
                available_weather[key] = set(item.get("weather_fields", []))
                if (plan.get("schema") == "mla-dynamical-plan-v1" and key in planned
                        and int(item.get("members_available") or 0) < MODEL_DEFINITIONS[item["model"]].expected_members):
                    partial.add(key)
            complete_keys = {
                key
                for key, (horizon, first_step) in planned.items()
                if available.get(key, (-1, 999))[0] >= horizon
                and available.get(key, (-1, 999))[1] <= first_step
                and required_weather.issubset(available_weather.get(key, set()))
            }
            missing = sorted(set(planned) - complete_keys)
            # A narrow retry can finish while the parent inventory still has gaps.
            complete = requested.issubset(complete_keys)
            manifest_key = str(plan.get("manifest_key", "archive_backfill"))
            manifest[manifest_key] = {
                **{key: value for key, value in plan.items() if key not in {"cycles", "pending_cycles"}},
                "status": "incomplete" if missing or partial else "complete",
                "planned_cycles": len(planned),
                "available_cycles": len(complete_keys),
                **({"partial_cycles": sorted(partial & complete_keys)}
                   if plan.get("schema") == "mla-dynamical-plan-v1" else {}),
                "missing_cycles": missing,
                "merged_utc": manifest["generated_utc"],
            }
        atomic_write_json(staging / target_path.name, manifest)
        publish_client_manifests(staging, manifest)
        files = list(dict.fromkeys(name for pair in staged.values() for name in pair))
        publish_staged(args.target, staging, files + indexes)
    print(f"Merged {len(set(merged))} archive cases into {target_path}")
    if args.cleanup and complete and args.run_root:
        resolved = args.run_root.resolve()
        if ".forecast-runs" not in resolved.parts:
            raise ValueError(f"Refusing to remove unexpected staging path {resolved}")
        # Even old, already-submitted finalizers execute this live module.
        # Never remove staging unless its raw TIGGE inputs are retained safely.
        preserve_staging(resolved)
        shutil.rmtree(resolved)
    if not complete and not args.allow_incomplete:
        raise SystemExit("Archive backfill is incomplete; staging was retained for retry")


if __name__ == "__main__":
    main()
