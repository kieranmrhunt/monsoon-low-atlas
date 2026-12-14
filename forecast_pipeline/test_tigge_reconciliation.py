"""Check the ECDS polling budget and the retry boundary with a local queue."""

import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import requests

from forecast_pipeline.forecast_core import iso_z
from forecast_pipeline.submit_tigge_requests import SCHEMA, pump
from forecast_pipeline.test_tigge_submit import FakeClient


class ReconciliationTests(unittest.TestCase):
    now = datetime(2026, 12, 14, 10, tzinfo=UTC)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.plan = self.root / "plan.json"
        self.state = self.root / "ecds-submit-state.json"
        self.cycle = {"model": "tigge-dwd", "cycle": "2026060300", "horizon_hours": 180}
        self.plan.write_text(json.dumps({"models": ["tigge-dwd"], "cycles": [self.cycle]}))
        self.client = FakeClient([], {})

    def save(self, status, age, **kwargs):
        attempt = {
            **self.cycle, "job_id": "test", "status": status,
            "submitted_utc": iso_z(self.now - timedelta(hours=age)), **kwargs,
        }
        self.state.write_text(json.dumps({"schema": SCHEMA, "attempts": [attempt]}))

    def poll(self, **kwargs):
        return pump(
            self.plan, self.root, self.root / "public", self.client,
            now=self.now, max_submissions=0, sequential=True, **kwargs,
        )

    def test_unknown_gets_one_last_check_at_each_configured_retry_boundary(self):
        for hours in (1.5, 36, 72):
            with self.subTest(hours=hours):
                self.client.job_calls.clear()
                self.save("unknown", hours, status_checked_utc=iso_z(self.now - timedelta(minutes=1)))
                first = self.poll(retry_after_hours=hours)
                self.assertEqual(first["eligible_cycles"], 1)
                self.assertEqual(len(self.client.job_calls), 2)
                second = self.poll(retry_after_hours=hours)
                self.assertEqual(len(self.client.job_calls), 3)
                self.assertEqual(second["attempt_status_counts"], {"unknown": 1})
                self.assertEqual(second["eligible_cycles"], 1)

    def test_longer_window_still_protects_a_recent_unknown(self):
        self.save("unknown", 48, status_checked_utc=iso_z(self.now - timedelta(hours=5)))
        result = self.poll(retry_after_hours=72)
        self.assertEqual(len(self.client.job_calls), 2)
        self.assertEqual(result["skipped"]["unconfirmed"], 1)

    def test_old_missing_id_does_not_hide_an_active_job_or_a_new_success(self):
        self.save("unknown", 100, status_checked_utc=iso_z(self.now - timedelta(hours=1)))
        self.client.jobs = [{"jobID": "test", "status": "running"}]
        result = self.poll()
        self.assertEqual(len(self.client.job_calls), 1)
        self.assertEqual(result["skipped"]["active"], 1)
        self.assertEqual(result["attempt_status_counts"], {"running": 1})
        self.client.jobs = [{"jobID": "test", "status": "successful"}]
        result = self.poll()
        self.assertEqual(result["skipped"]["remote_success"], 1)
        self.assertEqual(result["attempt_status_counts"], {"successful": 1})

    @staticmethod
    def missing(code):
        response = requests.Response()
        response.status_code = code
        return Mock(side_effect=requests.HTTPError(response=response))

    def test_old_missing_receipt_is_retired_without_resetting_retry_budget(self):
        for status, code in (("failed", 404), ("rejected", 410)):
            with self.subTest(status=status, code=code):
                self.save(status, 120, finished_utc=iso_z(self.now - timedelta(hours=100)))
                receipt = self.missing(code)
                first = self.poll(receipt_loader=receipt)
                self.assertEqual(len(first["reconciliation_errors"]), 1)
                second = self.poll(receipt_loader=receipt, max_attempts_per_cycle=1)
                receipt.assert_called_once_with("test")
                self.assertEqual(second["reconciliation_errors"], [])
                self.assertEqual(second["failure_details_pending"], 0)
                self.assertEqual(second["attempt_status_counts"], {status: 1})
                self.assertEqual(second["skipped"]["attempt_limit"], 1)
                self.assertFalse(second["queue_backoff_active"])

    def test_recent_rejection_keeps_quota_guard_even_with_short_retry_window(self):
        self.save("rejected", 240, finished_utc=iso_z(self.now - timedelta(minutes=10)))
        receipt = self.missing(404)
        first = self.poll(receipt_loader=receipt, retry_after_hours=0.1)
        self.assertTrue(first["queue_backoff_active"])
        self.assertEqual(first["failure_details_pending"], 1)
        result = self.poll(
            receipt_loader=lambda job: {"message": "user_queued_limit_exceeded"},
            retry_after_hours=0.1,
        )
        self.assertTrue(result["queue_backoff_active"])
        self.assertEqual(result["queue_rejected_attempts"], 1)

    def test_temporary_failure_and_long_retry_window_keep_receipts_pending(self):
        for code, retry in ((503, 36), (404, 72)):
            with self.subTest(code=code, retry=retry):
                self.save("failed", 100, finished_utc=iso_z(self.now - timedelta(hours=48)))
                result = self.poll(receipt_loader=self.missing(code), retry_after_hours=retry)
                self.assertEqual(result["failure_details_pending"], 1)


if __name__ == "__main__":
    unittest.main()
