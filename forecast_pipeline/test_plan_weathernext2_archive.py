"""Date-grid tests for the historical WeatherNext 2 source audit."""

import unittest
from datetime import UTC, datetime

from forecast_pipeline.plan_weathernext2_archive import cycles_between


class WeatherNext2ArchivePlanTests(unittest.TestCase):
    def test_inclusive_six_hourly_grid(self):
        start = datetime(2026, 6, 30, 12, tzinfo=UTC)
        end = datetime(2026, 7, 1, 6, tzinfo=UTC)
        self.assertEqual([value.strftime("%Y%m%d%H") for value in cycles_between(start, end)],
                         ["2026063012", "2026063018", "2026070100", "2026070106"])

    def test_rejects_bad_range_and_hours(self):
        start = datetime(2026, 6, 1, tzinfo=UTC)
        with self.assertRaises(ValueError):
            cycles_between(start, start.replace(hour=5))
        with self.assertRaises(ValueError):
            cycles_between(start, start.replace(day=1, month=5))


if __name__ == "__main__":
    unittest.main()
