#!/usr/bin/env python3
"""Check IMDAA monthly ZIP inventories before standardisation/tracking.

This reads ZIP central directories only. It does not treat a completed RDS
request or a valid ZIP container as proof that every requested field/time is
present. The precipitation interval convention needs a separate physics check.
"""

from __future__ import annotations

import argparse
import calendar
import json
import re
import zipfile
from collections import defaultdict
from pathlib import Path


PRESSURE_RE = re.compile(r"^(UGRD|VGRD|TMP|RH)-(850|700|500)mb_(\d{10})_.*\.nc$")
SURFACE_RE = re.compile(r"^(UGRD-10m|VGRD-10m|PRMSL-msl|PRES-sfc|APCP-sfc)_(\d{10})_.*\.nc$")
PRESSURE_GROUPS = {f"{field}-{level}mb" for field in ("UGRD", "VGRD", "TMP", "RH") for level in (850, 700, 500)}
SURFACE_GROUPS = {"UGRD-10m", "VGRD-10m", "PRMSL-msl", "PRES-sfc", "APCP-sfc"}


def expected_stamps(month: str, step_hours: int) -> set[str]:
    year, number = int(month[:4]), int(month[4:])
    return {
        f"{year:04d}{number:02d}{day:02d}{hour:02d}"
        for day in range(1, calendar.monthrange(year, number)[1] + 1)
        for hour in range(0, 24, step_hours)
    }


def zip_groups(path: Path, pattern: re.Pattern[str]) -> tuple[dict[str, set[str]], list[str], int]:
    groups: dict[str, set[str]] = defaultdict(set)
    duplicates: list[str] = []
    unknown = 0
    with zipfile.ZipFile(path) as archive:
        for member in archive.namelist():
            match = pattern.fullmatch(Path(member).name)
            if not match:
                unknown += 1
                continue
            *label, stamp = match.groups()
            group = f"{label[0]}-{label[1]}mb" if len(label) == 2 else label[0]
            if stamp in groups[group]:
                duplicates.append(f"{group}:{stamp}")
            groups[group].add(stamp)
    return dict(groups), duplicates, unknown


def audit_month(root: Path, month: str) -> dict[str, object]:
    if not re.fullmatch(r"\d{6}", month) or not 1 <= int(month[4:]) <= 12:
        raise ValueError("month must be YYYYMM")
    directory = root / month[:4] / month[4:]
    paths = {
        "pressure": directory / f"imdaa-pressure-{month}-all.zip",
        "surface": directory / f"imdaa-surface-{month}-all.zip",
        "surface_pressure": directory / f"imdaa-surface-pressure-{month}-all.zip",
    }
    result: dict[str, object] = {"month": month, "status": "ready", "products": {}}
    for kind in ("pressure", "surface"):
        path = paths[kind]
        if not path.is_file():
            result["products"][kind] = {"status": "missing_zip", "path": str(path)}
            result["status"] = "incomplete"
            continue
        pattern = PRESSURE_RE if kind == "pressure" else SURFACE_RE
        groups, duplicates, unknown = zip_groups(path, pattern)
        if kind == "surface" and paths["surface_pressure"].is_file():
            supplement, extra_duplicates, extra_unknown = zip_groups(paths["surface_pressure"], SURFACE_RE)
            for group, stamps in supplement.items():
                duplicates.extend(f"{group}:{stamp}" for stamp in groups.get(group, set()) & stamps)
                groups.setdefault(group, set()).update(stamps)
            duplicates.extend(extra_duplicates)
            unknown += extra_unknown
        # NCMRWF identifies 00/06/12/18 as pressure-level analysis times;
        # intervening 03/09/15/21 fields can be forecast products. Require
        # the analysis times throughout rather than mistake their absence
        # in older years for a gap in the underlying analyses.
        cadence = 6 if kind == "pressure" else 3
        expected = expected_stamps(month, cadence)
        allowed = expected_stamps(month, 3)
        expected_groups = PRESSURE_GROUPS if kind == "pressure" else SURFACE_GROUPS
        missing_groups = sorted(expected_groups - groups.keys())
        missing = {group: sorted(expected - groups[group]) for group in sorted(expected_groups & groups.keys()) if expected - groups[group]}
        unexpected = {group: sorted(groups[group] - allowed) for group in sorted(groups) if groups[group] - allowed}
        status = "ready" if not (missing_groups or missing or unexpected or duplicates or unknown) else "incomplete"
        result["products"][kind] = {
            "status": status,
            "path": str(path),
            "cadence_hours": cadence,
            "additional_three_hourly_fields": sum(len(stamps - expected) for stamps in groups.values()) if kind == "pressure" else 0,
            "groups": len(groups),
            "expected_per_group": len(expected),
            "missing_groups": missing_groups,
            "missing_count": sum(map(len, missing.values())),
            "missing_examples": {group: stamps[:4] for group, stamps in missing.items()},
            "unexpected_count": sum(map(len, unexpected.values())),
            "duplicates": duplicates[:8],
            "unrecognised_members": unknown,
        }
        if status != "ready":
            result["status"] = "incomplete"
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("month", nargs="+", help="One or more YYYYMM months")
    parser.add_argument("--root", type=Path, default=Path("data/reanalyses/imdaa/raw"))
    args = parser.parse_args()
    for month in args.month:
        print(json.dumps(audit_month(args.root, month), sort_keys=True))


if __name__ == "__main__":
    main()
