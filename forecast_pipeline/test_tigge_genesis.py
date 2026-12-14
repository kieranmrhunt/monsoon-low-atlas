import unittest
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from forecast_pipeline.prioritise_tigge_genesis import jjas_genesis, rank_genesis


class GenesisTests(unittest.TestCase):
    def test_first_position_precedes_month_filter(self):
        import pyarrow as pa
        import pyarrow.parquet as pq

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "catalogue.parquet"
            times = [datetime(2026, 6, 1), datetime(2026, 6, 2, 7), datetime(2026, 5, 31),
                     datetime(2026, 6, 2, 3), datetime(2025, 6, 11), datetime(2026, 10, 1)]
            pq.write_table(pa.table({"track_id": [1, 2, 1, 2, 3, 4], "time": times}), path)
            self.assertEqual(jjas_genesis(path, 2026), {2: times[3].replace(tzinfo=UTC)})

    def test_rank_without_changing_job_indices_or_backlog(self):
        cycles = ["2026060100", "2026060112", "2026063000", "2026063012", "2026070400",
                  "2026070412", "2018060100"]
        plan = {"schema": "mla-forecast-tigge-plan-v1", "cycles": [
            {"cycle": cycle, "model": "tigge-dwd", "priority_rank": i}
            for i, cycle in enumerate(cycles)
        ]}
        events = {10: datetime(2026, 6, 30, 15, tzinfo=UTC), 11: datetime(2026, 7, 4, 10, tzinfo=UTC)}
        result = rank_genesis(plan, events, 2026, {("tigge-dwd", cycles[0])})
        self.assertEqual([item["cycle"] for item in result["cycles"]], cycles)
        self.assertEqual([item["priority_rank"] for item in result["cycles"]], [0, 5, 3, 1, 2, 4, 6])
        self.assertEqual(result["cycles"][3]["priority_cases"], ["ERA5 10"])
        self.assertEqual(result["cycles"][0], plan["cycles"][0])
        self.assertEqual(result["cycles"][-1], plan["cycles"][-1])
        self.assertNotIn("priority_cases", plan["cycles"][3])
        plan["cycles"][1]["priority_rank"] = 0
        with self.assertRaises(ValueError):
            rank_genesis(plan, events, 2026, set())
