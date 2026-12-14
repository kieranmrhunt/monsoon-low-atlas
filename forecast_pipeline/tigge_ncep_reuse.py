"""Check archived NOAA GEFS runs for the NCEP series. Only --stage writes files."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
from collections import Counter
from pathlib import Path

import numpy as np

from .archive import AtlasVerifier, archive_manifest_entry, archive_payload
from .forecast_core import (
    atomic_write_json_gz, compact_track_payload, parse_cycle, track_sidecar_url, validate_cycle_payload,
)
from .sources import MODEL_DEFINITIONS, NcepAdapter, TiggeNcepAdapter, available_forecast_steps
from .update import read_manifest


NCEP = "tigge-ncep"
GEFS_MEMBERS = ["c00", *(f"p{n:02d}" for n in range(1, 31))]
VIRTUAL_DATASET = "noaa-gefs-forecast-16-day-0-5-degree-virtual"
VIRTUAL_SOURCE = {
    "provider": "NOAA/NCEP", "licence": "NOAA public data",
    "service": "dynamical.org virtual GRIB archive",
    "dataset": VIRTUAL_DATASET, "url": f"https://dynamical.org/catalog/{VIRTUAL_DATASET}/",
    "native_grid_degrees": 0.5,
    "retrieval": "STAC-discovered Icechunk; original-provider GRIB ranges; common 1-degree atlas grid",
}


def gefs_template(cycle: str) -> dict:
    """Use the current detector, grid and version metadata without fetching fields."""
    start = parse_cycle(cycle)
    if not TiggeNcepAdapter._uses_noaa(start) or start.hour not in (0, 12):
        raise ValueError("Outside twice-daily NOAA coverage")
    return NcepAdapter("gefs", workers=1)._payload(
        start, available_forecast_steps("gefs", start), [], GEFS_MEMBERS.copy(),
        np.empty(0), np.empty(0), [], [], publish_weather=False,
    )


def checked_gefs(root: Path, item: dict, entry: dict) -> tuple[dict, str]:
    """Check the full forecast and its map copy before using either."""
    cycle = item["cycle"]
    reference = gefs_template(cycle)
    if (item.get("first_step_hours", 0) != 0
            or item["horizon_hours"] != reference["horizon_hours"]
            or item.get("valid_time_count", len(reference["steps"])) != len(reference["steps"])):
        raise ValueError("Plan does not specify the complete GEFS lead axis")
    relative = f"archive/gefs/{cycle}.json.gz"
    sidecar = track_sidecar_url(relative)
    if entry["url"] != relative or entry["tracks_url"] != sidecar:
        raise ValueError("Unexpected GEFS archive URLs")
    raw = (root / relative).read_bytes()
    data = json.loads(gzip.decompress(raw))
    if data["schema"] != "mla-forecast-archive-cycle-v1":
        raise ValueError("Unexpected GEFS archive schema")
    for key in (
        "model", "cycle", "cycle_utc", "steps", "valid_times", "horizon_hours", "temporal_resolution_hours",
        "provider_maximum_available_lead", "grid", "members", "model_version", "method",
    ):
        if data[key] != reference[key]:
            raise ValueError(f"GEFS {key} differs from the NOAA adapter")
    if data["source"] not in (reference["source"], VIRTUAL_SOURCE):
        raise ValueError("Unrecognised or modified GEFS source")
    if (data["qa"]["status"] != "passed" or data["qa"]["errors"]
            or validate_cycle_payload(data)["status"] != "passed"):
        raise ValueError("GEFS quality checks failed")
    if any(t["member"] not in GEFS_MEMBERS for t in data["tracks"]):
        raise ValueError("Unknown GEFS track member")
    if not data["archive_coverage"]["complete_valid_time_axis"] or entry != archive_manifest_entry(
        data, relative, sidecar
    ):
        raise ValueError("GEFS archive index and payload disagree")
    with gzip.open(root / sidecar, "rt", encoding="utf-8") as stream:
        if json.load(stream) != compact_track_payload(data):
            raise ValueError("GEFS map and full archive payloads disagree")
    return data, hashlib.sha256(raw).hexdigest()


def ncep_payload(data: dict, checksum: str, verifier: AtlasVerifier) -> dict:
    """Preserve NOAA provenance and tracks. Refresh ERA5 verification against the active catalogue."""
    output = archive_payload(data, verifier)
    model = MODEL_DEFINITIONS[NCEP]
    output["model"] = {key: getattr(model, key) for key in ("id", "label", "centre", "kind", "description", "colour")}
    output["archive_reuse"] = {"url": f"archive/gefs/{data['cycle']}.json.gz", "sha256": checksum}
    if output["archive_coverage"] != data["archive_coverage"]:
        raise ValueError("GEFS archive counts disagree")
    return output


def reuse(
    public: Path, plan: dict, year: int, verifier: AtlasVerifier, *,
    stage: Path | None = None, include_dynamical: bool = False,
) -> dict:
    if plan.get("schema") != "mla-forecast-tigge-plan-v1":
        raise ValueError("Expected a TIGGE plan")
    if not TiggeNcepAdapter._uses_noaa(parse_cycle(f"{year}060100")):
        raise ValueError("The selected year predates the NOAA GEFS archive")
    manifest = read_manifest(public / "manifest.json")
    if verifier.coverage_end < manifest["catalogue_verification"]["coverage_end"]:
        raise ValueError("Local ERA5 catalogue predates the published catalogue")
    items = [row for row in plan["cycles"] if row["model"] == NCEP and
             f"{year}060100" <= row["cycle"] <= f"{year}093012"]
    sources = [row for row in manifest["archive"] if row["model"] == "gefs"]
    gefs = {row["cycle"]: row for row in sources}
    if len(gefs) != len(sources) or len({row["cycle"] for row in items}) != len(items):
        raise ValueError("Duplicate GEFS or NCEP cycle")
    published = {row["cycle"] for row in manifest["tigge_archive"] if row["model"] == NCEP}
    if stage is not None:
        if stage.resolve().is_relative_to(public.resolve()):
            raise ValueError("Staging must be outside the public archive")
        stage.mkdir(mode=0o700, parents=True, exist_ok=False)
    accepted = []
    skipped = {}
    service_counts = Counter()
    for item in items:
        cycle = item["cycle"]
        if cycle in published:
            continue
        if cycle not in gefs:
            skipped[cycle] = "Missing GEFS run"
            continue
        try:
            data, checksum = checked_gefs(public, item, gefs[cycle])
            if data["source"] == VIRTUAL_SOURCE and not include_dynamical:
                skipped[cycle] = "Requires --include-dynamical"
                continue
            output = ncep_payload(data, checksum, verifier)
        except (KeyError, TypeError, ValueError, OSError, EOFError) as exc:
            skipped[cycle] = str(exc)
            continue
        relative = f"tigge/{NCEP}/{cycle}.json.gz"
        accepted.append(archive_manifest_entry(output, relative))
        service_counts[data["source"]["service"]] += 1
        if stage is not None:
            atomic_write_json_gz(stage / relative, output)
    # Publish the private index last. The shared JSON writer changes parent permissions.
    if stage is not None and accepted:
        index = {"schema": manifest["schema"], "tigge_archive": accepted}
        tmp = stage / ".manifest.tmp"
        tmp.write_text(json.dumps(index, sort_keys=True, allow_nan=False) + "\n")
        tmp.rename(stage / "manifest.json")
    if stage is not None:
        # Retry other cases through the standard NCEP adapter, outside ECDS.
        remaining = sorted((item for item in items if item["cycle"] in skipped),
                           key=lambda item: item.get("priority_rank", float("inf")))
        with (stage / "jobs.tsv").open("x", encoding="utf-8") as stream:
            for i, item in enumerate(remaining, 1):
                print(i, NCEP, item["cycle"], item["horizon_hours"], item.get("first_step_hours", 0),
                      sep="\t", file=stream)
    return {
        "dry_run": stage is None, "planned": len(items),
        "already_published": len(items) - len(accepted) - len(skipped),
        "eligible": len(accepted), "by_service": dict(service_counts),
        "skipped": skipped, "staged": len(accepted) if stage is not None else 0,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--public-root", type=Path, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--year", type=int, required=True, help="June to September of this year")
    parser.add_argument("--stage", type=Path, help="New private directory for merge_archives")
    parser.add_argument("--include-dynamical", action="store_true",
                        help="Also accept GEFS from the dynamical.org index. Rounded values can differ from direct NOAA.")
    args = parser.parse_args()
    assets = Path(__file__).resolve().parents[1] / "assets"
    core = json.loads((assets / "atlas-build-manifest.json").read_text())["core"]
    result = reuse(args.public_root, json.loads(args.plan.read_text()), args.year, AtlasVerifier(assets / core),
                   stage=args.stage, include_dynamical=args.include_dynamical)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
