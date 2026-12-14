"""Exercise the one-request pilot and verify the recovery boundary."""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from forecast_pipeline.forecast_core import parse_cycle
from forecast_pipeline.recover_tigge_jobs import download_result, main as harvest, write_jobs
from forecast_pipeline.sources import TiggeAdapter
from forecast_pipeline.submit_tigge_requests import pump
from forecast_pipeline.test_tigge_submit import FakeClient
from forecast_pipeline.tigge_inputs import retained_input
from forecast_pipeline.tigge_pairs import paired_jobs, recover_pair, split_grib


class PairTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, {"LPS_TIGGE_INPUT_ARCHIVE": str(self.root / "retained")})
        env.start()
        self.addCleanup(env.stop)
        self.model = "tigge-dwd"
        self.cycles = ["2026063000", "2026063012"]
        self.items = [{"model": self.model, "cycle": cycle, "horizon_hours": 180, "priority_rank": i}
                      for i, cycle in enumerate(self.cycles[::-1])]
        self.trial = {"model": self.model, "date": "20260630"}
        self.plan = self.root / "plan.json"
        self.plan.write_text(json.dumps({"models": [self.model], "cycles": self.items, "pair_trial": self.trial}))
        self.state = self.root / "ecds-submit-state.json"
        self.client = FakeClient([], {})
        self.steps = tuple(range(0, 181, 6))
        self.axis = {(self.model, cycle): self.steps for cycle in self.cycles}
        request = TiggeAdapter(self.model).ecds_request(parse_cycle(self.cycles[0]), self.steps)
        self.receipt = {"collection-id": "tigge-forecasts", "created-at": "2026-12-01T00:00:00Z",
                        "request": dict(request, time=["00:00:00", "12:00:00"])}
        self.attempt = {"model": self.model, "pair_cycles": self.cycles, "job_id": "new-1"}

    def submit(self, **kwargs):
        return pump(self.plan, self.root, self.root / "public", self.client, sequential=True, **kwargs)

    def test_one_request_per_account_and_two_cycle_records(self):
        self.client.jobs = [{"jobID": "other", "status": "running"}]
        self.assertEqual(self.submit()["selected_for_submission"], 0)
        self.client.jobs = []
        self.assertEqual(self.submit(dry_run=True)["paired_cycles"], self.cycles)
        self.assertEqual(self.client.submissions, [])
        summary = self.submit()
        self.assertEqual(len(self.client.submissions), 1)
        self.assertEqual(self.client.submissions[0][1], self.receipt["request"])
        self.assertEqual(summary["submitted"], 1)
        attempts = json.loads(self.state.read_text())["attempts"]
        self.assertEqual(sorted(a["cycle"] for a in attempts), self.cycles)
        self.assertEqual({a["job_id"] for a in attempts}, {"new-1"})
        self.assertEqual({a["status"] for a in attempts}, {"accepted"})
        self.client.jobs = [{"jobID": "new-1", "status": "running"}]
        self.assertEqual(self.submit()["skipped"]["active"], 2)
        self.assertEqual(len(self.client.submissions), 1)
        self.assertFalse(paired_jobs(self.root, {"unrelated"}, {self.model}))
        self.assertEqual(set(paired_jobs(self.root, {"new-1"}, {self.model})), {"new-1"})

    def test_failed_pair_retries_as_single_cycles(self):
        self.submit()
        self.client.jobs = [{"jobID": "new-1", "status": "successful"}]
        invalid = [dict(self.attempt, cycle=cycle, pair_invalid="incomplete") for cycle in self.cycles]
        (self.root / "ecds-recovery.json").write_text(json.dumps({"records": invalid}))
        summary = self.submit()
        self.assertEqual(summary["paired_cycles"], [])
        self.assertEqual(summary["invalid_pair_jobs"], 1)
        self.assertEqual(summary["expired_results"], 0)
        self.assertEqual(self.client.submissions[-1][1]["time"], "12:00:00")

    def test_unequal_lead_axes_remain_independent(self):
        plan = json.loads(self.plan.read_text())
        plan["cycles"][1]["horizon_hours"] = 174
        self.plan.write_text(json.dumps(plan))
        self.assertFalse(self.submit()["paired_cycles"])
        self.assertEqual(self.client.submissions[0][1]["time"], "12:00:00")

    def test_harvester_remembers_invalid_pair_even_after_both_single_retries(self):
        self.submit()
        argv = ["harvest", "--created-after", "2026-12-01T00:00:00Z", "--models", self.model,
                "--run-root", str(self.root), "--public-root", str(self.root / "public"),
                "--resume-inventory", "--download"]
        path = self.root / "ecds-recovery.json"
        self.receipt["request"]["time"] = "00:00:00"
        with patch.object(sys, "argv", argv), patch.object(sys, "stdout", io.StringIO()), \
             patch("forecast_pipeline.recover_tigge_jobs.credentials", return_value="offline"), \
             patch("forecast_pipeline.recover_tigge_jobs.recent_successful_jobs", return_value=[{"jobID": "new-1"}]), \
             patch("forecast_pipeline.recover_tigge_jobs.get_json", return_value=self.receipt) as query:
            harvest()
            inventory = json.loads(path.read_text())
            self.assertEqual(inventory["invalid_pair_cycles"], 2)
            self.assertEqual(inventory["downloaded"], 0)
            self.assertEqual(inventory["inspected_pairs"], ["new-1"])
            for index, record in enumerate(inventory["records"]):
                record["job_id"] = f"single-{index}"
                record.pop("pair_invalid")
                public = self.root / "public" / "tigge" / self.model / f"{record['cycle']}.json.gz"
                public.parent.mkdir(parents=True, exist_ok=True)
                public.touch()
            path.write_text(json.dumps(inventory))
            harvest()
            self.assertEqual(query.call_count, 1)
            self.assertEqual(json.loads(path.read_text())["already_published"], 2)

    def test_unrelated_or_partial_receipt_cannot_reach_staging(self):
        self.receipt["request"]["param"] = "131/132"
        with patch("forecast_pipeline.recover_tigge_jobs.get_json", return_value=self.receipt):
            records = recover_pair(self.attempt, "test", self.root, self.axis)
        self.assertTrue(all(r["pair_invalid"] for r in records))
        self.assertFalse((self.root / "raw-tigge").exists())

    def test_invalid_grib_never_produces_a_staged_cycle(self):
        source = self.root / "bad.grib"
        source.write_bytes(b"not a pair")
        targets = {c: self.root / c for c in self.cycles}
        with self.assertRaises(ValueError):
            split_grib(source, targets, self.model, self.steps)

    def test_download_once_retain_two_cycles_and_resume(self):
        body = b"morningafternoon"
        md5 = hashlib.md5(body).hexdigest()
        asset = {"asset": {"value": {"href": "temporary", "file:checksum": md5, "file:size": len(body)}}}
        response = MagicMock()
        response.__enter__.return_value = response
        response.headers = {"ETag": md5}
        response.iter_content.return_value = iter([body])

        def split(source, targets, model, steps):
            self.assertEqual(source.read_bytes(), body)
            targets[self.cycles[0]].write_bytes(b"morning")
            targets[self.cycles[1]].write_bytes(b"afternoon")

        with patch("forecast_pipeline.recover_tigge_jobs.get_json", side_effect=[self.receipt, asset]), \
             patch("forecast_pipeline.recover_tigge_jobs.requests.get", return_value=response) as get, \
             patch("forecast_pipeline.tigge_pairs.split_grib", side_effect=split):
            records = recover_pair(self.attempt, "test", self.root, self.axis)
            for record in records:
                self.assertNotIn("asset_url", record)
                self.assertEqual(record["pair_checksum"], md5)
                kept = retained_input(self.model, record["cycle"], record["request"])
                self.assertIsNotNone(kept)
                target = download_result(record, self.root / "raw-tigge")
                target.unlink()
                self.assertEqual(download_result(record, self.root / "raw-tigge").read_bytes(), kept.read_bytes())
            self.assertEqual(get.call_count, 1)
            self.assertEqual(write_jobs(self.root / "jobs.tsv", records), 2)
