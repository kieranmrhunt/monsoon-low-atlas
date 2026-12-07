"""Outage planning must not inherit a stale manifest's end date."""
from datetime import UTC, datetime
import unittest

from forecast_pipeline.plan_recent import planned_recent_cycles


class RecentPlanTests(unittest.TestCase):
    def setUp(self):
        self.manifest = {"latest": {
            model: {"cycle_utc": "2026-10-21T00:00:00Z"}
            for model in ("gfs", "graphcast-noaa", "gefs-extended")
        }}

    def test_default_uses_each_published_latest(self):
        rows = planned_recent_cycles(self.manifest, 72)
        self.assertEqual(max(row["cycle"] for row in rows), "2026102100")
        self.assertEqual(min(row["cycle"] for row in rows), "2026101800")

    def test_outage_end_overrides_stale_manifest_without_mutating_it(self):
        rows = planned_recent_cycles(self.manifest, 96, through=datetime(2026, 10, 26, tzinfo=UTC))
        self.assertEqual(max(row["cycle"] for row in rows), "2026102600")
        self.assertEqual(min(row["cycle"] for row in rows), "2026102200")
        self.assertEqual(self.manifest["latest"]["gfs"]["cycle_utc"], "2026-10-21T00:00:00Z")
        by_model = {model: [row["cycle"] for row in rows if row["model"] == model]
                    for model in self.manifest["latest"]}
        self.assertEqual(len(by_model["gfs"]), 17)
        self.assertEqual(len(by_model["graphcast-noaa"]), 9)
        self.assertEqual(len(by_model["gefs-extended"]), 5)
        self.assertTrue(all(cycle[-2:] in {"00", "12"} for cycle in by_model["graphcast-noaa"]))
        self.assertTrue(all(cycle.endswith("00") for cycle in by_model["gefs-extended"]))

    def test_invalid_interval_rejected(self):
        for hours in (-6, 5):
            with self.assertRaises(ValueError):
                planned_recent_cycles(self.manifest, hours)
        with self.assertRaises(ValueError):
            planned_recent_cycles(self.manifest, 72, through=datetime(2026, 10, 26, 1, tzinfo=UTC))


if __name__ == "__main__":
    unittest.main()
