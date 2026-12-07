"""Tests for inventory-backed GraphCast seasonal plans."""

from __future__ import annotations

import gzip
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from forecast_pipeline.plan_graphcast_archive import main


class GraphCastSeasonalPlanTests(unittest.TestCase):
    def test_inventoried_2026_cycles_do_not_depend_on_2025_era5_catalogue(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            core = root / "core.json.gz"
            with gzip.open(core, "wt", encoding="utf-8") as stream:
                json.dump({"meta": {"coverage_end": "2025-12-31T23:00:00Z",
                                    "catalogue_version": "v5.6"},
                           "track_fields": ["start_ms", "end_ms"], "tracks": []}, stream)
            inventory = root / "inventory.json"
            inventory.write_text(json.dumps({"objects": [
                {"cycle": "2026053100"}, {"cycle": "2026060100"},
                {"cycle": "2026060112"}, {"cycle": "2026060206"},
                {"cycle": "2026100100"},
            ]}), encoding="utf-8")
            plan_path, jobs_path = root / "plan.json", root / "jobs.tsv"
            argv = ["plan_graphcast_archive", "--atlas-core", str(core),
                    "--inventory", str(inventory), "--output", str(plan_path),
                    "--jobs", str(jobs_path), "--start", "2026-06-01",
                    "--end", "2026-09-30"]
            with patch.object(sys, "argv", argv):
                main()
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            self.assertEqual([item["cycle"] for item in plan["cycles"]],
                             ["2026060100", "2026060112"])
            self.assertEqual(plan["desired_cycles"], 2)
            self.assertEqual(plan["eligible_catalogue_tracks"], None)
            self.assertIn("independent of the frozen ERA5", plan["selection_policy"])
            self.assertEqual(len(jobs_path.read_text(encoding="utf-8").splitlines()), 2)


if __name__ == "__main__":
    unittest.main()
