"""Exercise graduated ECDS requests against a local submission ledger."""

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from forecast_pipeline.submit_tigge_requests import SCHEMA, busy_between_scans, pump
from forecast_pipeline.test_tigge_submit import FakeClient
from forecast_pipeline.tigge_batching import batch_days, companions
from forecast_pipeline.tigge_pairs import batch_request


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.model = "tigge-dwd"
        self.cycles = ["2026063000", "2026063012"]
        self.plan = {"batch_days": 4, "pair_trial": {"model": self.model, "date": "20260630"},
                     "models": [self.model], "cycles": []}
        single = dict(model=self.model, cycle="2026060100", job_id="single", status="successful",
                      submitted_utc="2026-12-02T00:00:00Z", finished_utc="2026-12-02T02:00:00Z")
        self.state = {"schema": SCHEMA, "attempts": [single]}
        self.records = []
        self.public = set()
        self.add_batch("pilot", self.cycles)

    def add_batch(self, job, cycles, hours=3, model=None):
        model = model or self.model
        for cycle in cycles:
            self.state["attempts"].append(dict(
                model=model, cycle=cycle, pair_cycles=cycles, job_id=job, status="successful",
                submitted_utc="2026-12-11T00:00:00Z", finished_utc=f"2026-12-11T{hours:02d}:00:00Z"))
            self.records.append(dict(model=model, cycle=cycle, job_id=job, pair_cycles=cycles,
                                     pair_checksum="abc", retained_path="retained"))
            self.public.add((model, cycle))

    def days(self, model=None):
        return batch_days(model or self.model, self.plan, self.state, self.records, self.public)

    def test_requires_opt_in_and_every_pilot_run_published_and_retained(self):
        self.assertEqual(self.days(), 2)
        self.assertEqual(self.days("tigge-mf"), 1)
        self.plan["batch_days"] = 0
        self.assertEqual(self.days(), 0)
        self.plan["batch_days"] = 4
        self.public.remove((self.model, self.cycles[0]))
        self.assertEqual(self.days(), 0)
        self.public.add((self.model, self.cycles[0]))
        self.records[0].pop("pair_checksum")
        self.assertEqual(self.days(), 0)

    def test_speed_and_failure_control_batch_size(self):
        four = ["2026070300", "2026070312", "2026070400", "2026070412"]
        self.add_batch("two_days", four, hours=5)
        self.assertEqual(self.days(), 4)
        self.state["attempts"][-4]["finished_utc"] = "2026-12-11T09:00:00Z"
        self.assertEqual(self.days(), 1)
        self.records[-1]["pair_invalid"] = "missing lead"
        self.assertEqual(self.days(), 1)
        self.assertEqual(self.days("tigge-ukmo"), 1)
        self.records[0]["pair_invalid"] = "wrong centre"
        self.assertEqual(self.days(), 0)

    def test_two_slow_pairs_restore_individual_requests_for_this_centre(self):
        self.add_batch("slow1", ["2026070300", "2026070312"], hours=5)
        self.assertEqual(self.days(), 1)
        self.add_batch("slow2", ["2026070400", "2026070412"], hours=6)
        self.assertEqual(self.days(), 0)
        self.assertEqual(self.days("tigge-eccc"), 1)

    def test_skips_unavailable_dates_and_never_bridges_gaps(self):
        rows = [dict(cycle=f"202607{day:02d}{hour}", horizon_hours=180, model=self.model)
                for day in range(1, 6) for hour in ("00", "12")]
        rows[0]["horizon_hours"] = 174
        rows[6]["model"] = "tigge-eccc"
        selected = companions(rows[5], rows, {}, 4, "2026")
        self.assertEqual(selected, rows[2:5])
        self.assertEqual(companions(rows[5], rows, {(self.model, "2026070300"): {}}, 4, "2026"), [])
        self.assertEqual(companions(rows[5], rows, {}, 4, "2025"), [])
        for bad in [[], self.cycles[::-1], self.cycles + ["2026070200", "2026070212"]]:
            with self.assertRaises(ValueError):
                batch_request({}, bad)

    def test_one_id_for_four_starts_then_no_duplicate_while_active(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cycles = ["2026070412", "2026070400", "2026070312", "2026070300"]
            self.plan["cycles"] = [dict(cycle=c, model=self.model, horizon_hours=180) for c in cycles]
            (root / "plan.json").write_text(json.dumps(self.plan))
            (root / "ecds-submit-state.json").write_text(json.dumps(self.state))
            (root / "ecds-recovery.json").write_text(json.dumps({"records": self.records}))
            (root / "manifest.json").write_text(json.dumps({
                "schema": "mla-forecast-manifest-v1",
                "tigge_archive": [{"model": self.model, "cycle": c} for c in self.cycles]}))
            client = FakeClient([], {})
            def submit():
                return pump(root / "plan.json", root, root, client, sequential=True)
            self.assertEqual(submit()["paired_cycles"], sorted(cycles))
            self.assertEqual(client.submissions[0][1]["date"], "2026-07-03/2026-07-04")
            entries = json.loads((root / "ecds-submit-state.json").read_text())["attempts"][-4:]
            self.assertEqual({a["cycle"] for a in entries}, set(cycles))
            self.assertEqual({a["job_id"] for a in entries}, {"new-1"})
            client.jobs = [{"jobID": "new-1", "status": "running"}]
            self.assertEqual(submit()["skipped"]["active"], 4)
            self.assertEqual(len(client.submissions), 1)

    def test_noaa_and_weatherbench_need_no_ecds_slots(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plan = {"models": ["tigge-ncep", "tigge-ecmwf"], "cycles": [
                dict(cycle="2026061200", model="tigge-ncep", horizon_hours=384),
                dict(cycle="2020061200", model="tigge-ecmwf", horizon_hours=360),
                dict(cycle="2016061200", model="tigge-ncep", horizon_hours=384)]}
            (root / "plan.json").write_text(json.dumps(plan))
            client = FakeClient([], {})
            result = pump(root / "plan.json", root, root, client, sequential=True)
            self.assertEqual(result["skipped"]["other_provider"], 2)
            self.assertEqual(client.submissions[0][1]["date"], "2016-06-12")

    def test_light_polls_never_hide_a_free_slot_or_postpone_the_full_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            client = FakeClient([{"jobID": "other", "status": "accepted"}], {})
            now = datetime(2026, 12, 14, 10, 15, tzinfo=timezone.utc)
            self.assertFalse(busy_between_scans(client, path, now))
            path.write_text(json.dumps({"updated_utc": "2026-12-14T10:00:00Z"}))
            self.assertFalse(busy_between_scans(client, path, now))
            self.assertEqual(client.job_calls, [])
            self.assertTrue(busy_between_scans(client, path, now.replace(minute=5)))
            client.jobs[0]["status"] = "running"
            self.assertTrue(busy_between_scans(client, path, now.replace(minute=10)))
            client.jobs[0]["status"] = "successful"
            self.assertFalse(busy_between_scans(client, path, now.replace(minute=12)))
            self.assertEqual(len(client.job_calls), 3)
