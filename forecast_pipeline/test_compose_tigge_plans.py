import unittest

from forecast_pipeline.compose_tigge_plans import compose


def plan(key, cycles):
    return {
        "schema": "mla-forecast-tigge-plan-v1",
        "manifest_key": key,
        "models": ["tigge-ecmwf"],
        "requested_start_utc": "2025-01-01T00:00:00Z",
        "requested_end_utc": "2026-09-30T12:00:00Z",
        "cycles": [
            {"model": "tigge-ecmwf", "cycle": cycle, "first_step_hours": 0,
             "horizon_hours": 360, "valid_time_count": 61}
            for cycle in cycles
        ],
    }


class ComposeTiggePlansTests(unittest.TestCase):
    def test_priority_and_focus_order(self):
        priority = plan("jjas2026", ["2026060100", "2026082900"])
        existing = plan("old", ["2025070100"])
        result = compose(priority, existing, [("tigge-ecmwf", "2026082900")])
        self.assertEqual([item["cycle"] for item in result["cycles"]], [
            "2026082900", "2026060100", "2025070100",
        ])
        self.assertEqual([item["priority_rank"] for item in result["cycles"]], [0, 1, 2])

    def test_conflicting_duplicate_rejected(self):
        priority = plan("jjas2026", ["2026060100"])
        existing = plan("old", ["2026060100"])
        existing["cycles"][0]["horizon_hours"] = 180
        with self.assertRaisesRegex(ValueError, "conflicting TIGGE lead axis"):
            compose(priority, existing)
