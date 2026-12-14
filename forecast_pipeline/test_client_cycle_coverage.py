"""Check the archive projection without contacting forecast providers."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime, timedelta
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from forecast_pipeline.forecast_core import (
    ARCHIVE_CLIENT_MANIFEST,
    LATEST_CLIENT_MANIFEST,
    client_cycle_coverage,
    publish_client_manifests,
)


class ClientCycleCoverageTests(unittest.TestCase):
    def test_rolling_window_uses_each_streams_published_start_and_schedule(self):
        manifest = {"latest": {}, "recent": {}, "archive": []}
        missing = []
        for model, hour, interval in (
            ("gfs", 18, 6), ("graphcast-noaa", 12, 12),
            ("graphcast-ifs-noaa", 0, 12), ("gefs-extended", 0, 24),
        ):
            stop = datetime(2026, 12, 13, hour, tzinfo=UTC)
            manifest["latest"][model] = {"cycle_utc": stop.isoformat()}
            for index in range(1, 14 * 24 // interval):
                time = stop - timedelta(hours=index * interval)
                row = {"model": model, "cycle": time.strftime("%Y%m%d%H")}
                if index == 1:
                    manifest["recent"][model] = [row]
                elif index == 5:
                    missing.append(f"{model}:{row['cycle']}")
                else:
                    manifest["archive"].append(row)
        original = deepcopy(manifest)
        result = client_cycle_coverage(manifest)
        self.assertEqual(result["recent_coverage_days"], 14)
        self.assertEqual(result["missing_cycles"], sorted(missing))
        self.assertEqual(result["planned_backfill_cycles"], [])
        self.assertEqual(manifest, original)

    def test_incomplete_or_unscheduled_latest_records_cannot_create_outages(self):
        manifest = {"latest": {
            "gfs": {"cycle": "2026100212"},
            "ifs": {"cycle_utc": "not a timestamp"},
            "gefs-extended": {"cycle_utc": "2026-12-14T06:00:00Z"},
            "graphcast-noaa": {"cycle_utc": "2026-12-14T00:30:00Z"},
            "unknown": {"cycle_utc": "2026-12-14T00:00:00Z"},
        }}
        self.assertEqual(client_cycle_coverage(manifest)["missing_cycles"], [])

    def test_only_explicit_jjas_aifs_ens_plan_gaps_are_eligible(self):
        plan = {
            "start_utc": "2026-06-01T00:00:00Z", "end_utc": "2026-09-30T23:59:00Z",
            "models": ["aifs-ens"], "planned_cycles": 488,
            "missing_cycles": [
                "aifs-ens:2026080818", "aifs-ens:2026080818", "aifs-ens:2026080900",
                "aifs-ens:2026100100", "aifs-ens:2026053118", "aifs-ens:2026080903",
                "aifs:2026080912",
            ],
        }
        manifest = {
            "dynamical_archive": plan,
            "archive": [{"model": "aifs-ens", "cycle": "2026080900"}],
        }
        self.assertEqual(client_cycle_coverage(manifest)["missing_cycles"], ["aifs-ens:2026080818"])
        for key, value in (("planned_cycles", 30), ("models", ["aifs"]), ("end_utc", "2026-10-31T23:59:00Z")):
            manifest["dynamical_archive"] = {**plan, key: value}
            self.assertEqual(client_cycle_coverage(manifest)["missing_cycles"], [])

    def test_tigge_queue_keeps_only_eligible_unpublished_starts(self):
        centres = ("dwd", "eccc", "ecmwf", "jma", "kma", "mf", "ncep", "ukmo")
        cycles = [
            f"tigge-{centre}:{datetime(2026, 6, 1) + timedelta(hours=12 * i):%Y%m%d%H}"
            for centre in centres for i in range(244)
        ]
        manifest = {
            "tigge_priority_2026_recovery": {"missing_cycles": cycles + [
                cycles[0], "tigge-bom:2026060100", "tigge-imd:2026080100",
                "tigge-jma:2026070106", "tigge-ukmo:2026100100", "tigge-ncep:2025082600",
            ]},
            "tigge_archive": [{"model": "tigge-dwd", "cycle": "2026060100"}],
        }
        result = client_cycle_coverage(manifest)
        self.assertEqual(result["missing_cycles"], [])
        self.assertEqual(result["planned_backfill_cycles"], sorted(cycles[1:]))

    def test_only_archive_projection_contains_coverage_and_no_private_plan_metadata(self):
        manifest = {"tigge_priority_2026_recovery": {
            "missing_cycles": ["tigge-mf:2026060300"], "source_plans": ["private-plan"],
        }}
        with TemporaryDirectory() as temp:
            root = Path(temp)
            publish_client_manifests(root, manifest)
            with gzip.open(root / ARCHIVE_CLIENT_MANIFEST, "rt") as stream:
                archive = json.load(stream)
            with gzip.open(root / LATEST_CLIENT_MANIFEST, "rt") as stream:
                latest = json.load(stream)
        self.assertEqual(archive["planned_backfill_cycles"], ["tigge-mf:2026060300"])
        self.assertNotIn("private-plan", json.dumps(archive))
        self.assertNotIn("missing_cycles", latest)
        self.assertNotIn("planned_backfill_cycles", latest)


if __name__ == "__main__":
    unittest.main()
