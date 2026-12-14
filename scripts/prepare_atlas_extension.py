#!/usr/bin/env python3
"""Check a v5.6 extension against its published files and prepare atlas metadata."""
import argparse
import hashlib
import json
from pathlib import Path

import pandas as pd


def prepare(root: Path, output: Path, baseline: Path) -> None:
    def read(path):
        return json.loads(path.read_text())

    package = root / "catalogue"
    manifest = read(package / "manifest.json")
    record = read(root / "zenodo/published-record.json")
    period = manifest["analysis_period"]
    start, end = map(pd.Timestamp, [period["start"], period["end"]])
    months = pd.date_range(start, end, freq="MS")
    if start != months[0] or end + pd.Timedelta(hours=1) != months[-1] + pd.offsets.MonthBegin():
        raise ValueError("Expected a complete set of calendar months")
    if len(months) != period["calendar_months"] or not record["submitted"]:
        raise ValueError("Check the analysis period and Zenodo publication")
    groups = ("historical_source_checks", "package_checks", "qa_checks", "extension_checks")
    for group in groups:
        checks = manifest[group]
        if not checks or any(value is not True for value in checks.values()):
            raise ValueError(f"Failed {group}")
    source = manifest["source_checks"]
    if not all(source[key] for key in ("coverage_ok", "analysis_final_verified", "values_match")):
        raise ValueError("ERA5 source check failed")

    stem = f"lps-v5.6-era5-{start.year}-{end:%Y%m}-core"
    files = {}
    for suffix in (".parquet", ".csv.gz"):
        path = package / "candidate-release" / (stem.replace("lps-", "lps_", 1) + suffix)
        receipt = next(f for f in record["files"] if f["key"] == path.name)
        digests = manifest["files"][str(path.relative_to(package))]
        with path.open("rb") as stream:
            sha = hashlib.file_digest(stream, "sha256").hexdigest()
        with path.open("rb") as stream:
            md5 = hashlib.file_digest(stream, "md5").hexdigest()
        if sha != digests["sha256"] or receipt["checksum"] != f"md5:{md5}" or path.stat().st_size != receipt["size"]:
            raise ValueError(f"Checksum or size mismatch for {path.name}")
        files[suffix] = {"path": path.name, "bytes": receipt["size"], "sha256": sha}
    parquet = files[".parquet"]
    df = pd.read_parquet(package / "candidate-release" / parquet["path"])
    times = pd.to_datetime(df["time"], utc=True)
    if not times.between(start, end).all() or not times.groupby(df.track_id).diff().dropna().eq(pd.Timedelta(hours=1)).all():
        raise ValueError("Invalid track times")
    rows, events = len(df), int(df.track_id.nunique())
    if (rows, events) != (manifest["catalogue"]["rows"], manifest["catalogue"]["events"]):
        raise ValueError("Catalogue counts differ from the assembly manifest")
    observed = int(df.position_source.eq("observed").sum())
    first, last = [t.isoformat().replace("+00:00", "Z") for t in (times.min(), times.max())]
    doi = record["doi"]
    provisional = not source["interpolation_final_verified"]
    catalogue = {**parquet, "analysis_start": period["start"], "analysis_end": period["end"],
                 "first_position": first, "last_position": last, "rows": rows,
                 "physical_events": events, "observed_rows": observed, "posterior_rows": rows-observed,
                 "source_calendar_months_audited": len(months)}
    publication = {"zenodo_record": record["id"], "zenodo_status": "published",
                   "zenodo_doi": doi, "published_on": record["metadata"]["publication_date"]}
    audit = {"status": "pass", "analysis_period": period, "provisional": provisional,
             "historical_source_checks": manifest["historical_source_checks"],
             "extension_period": manifest["extension_period"],
             "source_checks": {key: source[key] for key in ("analysis_final_verified", "interpolation_final_verified", "values_match")}}
    output.mkdir(parents=True, exist_ok=True)

    def write(suffix, value):
        (output / f"{stem}.{suffix}.json").write_text(json.dumps(value, indent=2) + "\n")

    write("completion-audit", audit)
    write("qa", {"status": "pass", **{key: manifest[key] for key in groups[1:]}})
    write("release-manifest", {"schema": "lps-v5.6-release-manifest-v1", "status": "published",
                               "catalogue": catalogue, "csv": files[".csv.gz"], "publication": publication,
                               "continuity": {"complete_hourly_spans": True, "non_hourly_steps": 0},
                               "source_coverage": audit})
    protocol = read(baseline / "lps-v5.6-era5-1940-2025-core.calibration-protocol.json")
    protocol["historical_source_coverage_audit"] = protocol.pop("source_coverage_audit")
    write("calibration-protocol", protocol)
    write("metadata", {"version": "5.6", "catalogue": parquet["path"], "doi": doi,
                       "sha256": parquet["sha256"], "schema_columns": len(df.columns),
                       "time_coverage": period, "provisional": provisional,
                       "rows": {"total": rows, "observed": observed, "posterior": rows-observed},
                       "tracks": {"physical_events": events},
                       "qa": {"all_release_gates_passed": True, "hourly_step_violations": 0, "duplicate_track_times": 0}})
    report = (f"# ERA5 LPS v5.6, {start:%B %Y} to {end:%B %Y}\n\n"
              f"[Zenodo](https://doi.org/{doi}) contains {events:,} tracks and {rows:,} hourly positions. "
              f"The analysis ends at {end:%H UTC on %d %B %Y}.\n\n"
              f"Each track has one position per hour. {observed:,} positions are detector fixes and "
              f"{rows-observed:,} are interpolated.\n")
    if provisional:
        report += (f"\nThe last two hours are provisional. Interpolation uses ERA5T pressure levels "
                   f"at {(end + pd.Timedelta(hours=1)):%H UTC on %d %B %Y}.\n")
    (output / f"{stem}.quality-report.md").write_text(report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("extension", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--baseline", type=Path, default=Path("data"))
    args = parser.parse_args()
    prepare(args.extension, args.output, args.baseline)
