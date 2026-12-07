from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

from .pump_imdaa import is_canary, pump


class ImdaaPumpTest(unittest.TestCase):
    def test_one_day_request_is_canary(self) -> None:
        self.assertTrue(is_canary({"days": ["01"]}))

    def test_month_request_is_not_canary(self) -> None:
        self.assertFalse(is_canary({"days": [f"{day:02d}" for day in range(1, 32)]}))

    def test_pump_reuses_one_authenticated_client(self) -> None:
        client = object()
        ledger = {
            "requests": {
                "first": {"days": ["01"], "sha256": "a", "status": "complete"},
                "second": {"days": ["02"], "sha256": "b", "status": "complete"},
            }
        }
        with (
            patch("reanalysis_pipeline.pump_imdaa.refresh_status", return_value={"complete": 2}) as status,
            patch("reanalysis_pipeline.pump_imdaa.download_completed", return_value=0) as download,
            patch("reanalysis_pipeline.pump_imdaa.read_ledger", return_value=ledger),
            patch("reanalysis_pipeline.pump_imdaa.submit_requests", return_value=1) as submit,
        ):
            result = pump(Path("ledger.json"), Path("raw"), maximum_active=8, client=client)
        status.assert_called_once_with(Path("ledger.json"), client=client)
        download.assert_called_once_with(
            Path("ledger.json"), Path("raw"), maximum=8, client=client
        )
        self.assertIs(submit.call_args.kwargs["client"], client)
        self.assertEqual(result["submitted"], 1)

    def test_repairs_share_capacity_with_new_requests(self) -> None:
        client = object()
        ledger = {
            "requests": {
                "canary-a": {"days": ["01"], "sha256": "a", "status": "complete"},
                "canary-b": {"days": ["02"], "sha256": "b", "status": "complete"},
                "legacy": {
                    "kind": "surface", "year": 1985, "month": 7,
                    "days": [f"{day:02d}" for day in range(1, 32)],
                    "sha256": "c", "status": "complete", "payload": {"variables": ["APCP-sfc"]},
                },
            }
        }
        with (
            patch("reanalysis_pipeline.pump_imdaa.refresh_status", return_value={}),
            patch("reanalysis_pipeline.pump_imdaa.download_completed", return_value=0),
            patch("reanalysis_pipeline.pump_imdaa.read_ledger", return_value=ledger),
            patch("reanalysis_pipeline.pump_imdaa.submit_requests", return_value=1) as submit,
        ):
            result = pump(Path("ledger.json"), Path("raw"), maximum_active=8, client=client)
        self.assertEqual(submit.call_count, 2)
        self.assertEqual(submit.call_args_list[0].kwargs["maximum"], 1)
        self.assertEqual(submit.call_args_list[1].kwargs["maximum"], 7)
        self.assertEqual(result["submitted_surface_pressure_repairs"], 1)

    def test_completed_undownloaded_jobs_limit_new_submissions(self) -> None:
        ledger = {
            "requests": {
                "canary-a": {"days": ["01"], "sha256": "a", "status": "complete"},
                "canary-b": {"days": ["02"], "sha256": "b", "status": "complete"},
                "waiting": {"days": [f"{day:02d}" for day in range(1, 32)], "status": "completed"},
            }
        }
        with (
            patch("reanalysis_pipeline.pump_imdaa.refresh_status", return_value={}),
            patch("reanalysis_pipeline.pump_imdaa.download_completed", return_value=0),
            patch("reanalysis_pipeline.pump_imdaa.read_ledger", return_value=ledger),
            patch("reanalysis_pipeline.pump_imdaa.submit_requests", return_value=1) as submit,
        ):
            result = pump(Path("ledger.json"), Path("raw"), maximum_active=8, client=object())
        self.assertEqual(result["awaiting_download"], 1)
        self.assertEqual(submit.call_args.kwargs["maximum"], 7)


if __name__ == "__main__":
    unittest.main()
