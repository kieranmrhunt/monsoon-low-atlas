#!/usr/bin/env python3
"""Contract tests for non-blocking ECDS TIGGE submission."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from forecast_pipeline.forecast_core import iso_z
from forecast_pipeline.sources import TiggeAdapter
from forecast_pipeline.submit_tigge_requests import _job_payload, _queue_backoff, pump
from forecast_pipeline.prioritise_tigge_cases import merge_cases


class FakeJobs:
    def __init__(self, jobs: list[dict[str, str]], next_page=None):
        self.json = {"jobs": jobs}
        self.next = next_page


class FakeRemote:
    def __init__(self, request_id: str, payload=None):
        self.request_id = request_id
        self.payload = payload or {"status": "accepted"}

    @property
    def json(self):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class FakeClient:
    def __init__(self, jobs: list[dict[str, str]], receipts: dict[str, dict]):
        self.jobs = jobs
        self.receipts = receipts
        self.submissions: list[tuple[str, dict]] = []
        self.job_kwargs: dict = {}
        self.job_calls: list[dict] = []
        self.page_size = 1000
        self.submit_payload = None

    def get_jobs(self, **kwargs):
        self.job_kwargs = kwargs
        self.job_calls.append(kwargs)
        jobs = [j for j in self.jobs if j.get("status") in kwargs.get("status", [])]
        page = None
        for start in reversed(range(0, len(jobs), self.page_size)):
            page = FakeJobs(jobs[start:start + self.page_size], page)
        return page or FakeJobs([])

    def get_receipt(self, request_id: str):
        return self.receipts[request_id]

    def submit(self, collection_id: str, request: dict):
        self.submissions.append((collection_id, request))
        return FakeRemote(f"new-{len(self.submissions)}", self.submit_payload)


class TiggeSubmissionTests(unittest.TestCase):
    def test_recovered_historical_cycle_is_not_resubmitted_after_retry_interval(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plan = root / "plan.json"
            plan.write_text(json.dumps({"models": ["tigge-ukmo"], "cycles": [
                {"model": "tigge-ukmo", "cycle": "2016070100", "first_step_hours": 0,
                 "horizon_hours": 174, "valid_time_count": 30}
            ]}))
            (root / "ecds-submit-state.json").write_text(json.dumps({
                "schema": "mla-ecds-tigge-submit-state-v1", "attempts": [
                    {"model": "tigge-ukmo", "cycle": "2016070100", "job_id": "delivered",
                     "submitted_utc": "2026-10-01T00:00:00Z", "status": "running"}
                ]
            }))
            (root / "ecds-recovery.json").write_text(json.dumps({"records": [
                {"model": "tigge-ukmo", "cycle": "2016070100", "horizon_hours": 174}
            ]}))
            client = FakeClient([], {})
            result = pump(plan, root, root / "public", client,
                          now=datetime(2026, 10, 7, tzinfo=UTC))
            self.assertEqual(result["skipped"]["remote_success"], 1)
            self.assertEqual(client.submissions, [])

    def test_priority_precedes_cursor_and_keeps_background_position(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cycles = [
                {"model": "tigge-ecmwf", "cycle": cycle, "horizon_hours": 24, "first_step_hours": 0}
                for cycle in ("2016062700", "2016062800", "2016070100", "2025071200")
            ]
            cycles[2].update(priority_rank=0, priority_cases=["INCOMPASS"])
            cycles[3].update(priority_rank=1, priority_cases=["India 2025"])
            plan = root / "plan.json"
            plan.write_text(json.dumps({"models": ["tigge-ecmwf"], "cycles": cycles}))
            state = root / "ecds-submit-state.json"
            state.write_text(json.dumps({"schema": "mla-ecds-tigge-submit-state-v1", "cursor": 1, "attempts": []}))
            client = FakeClient([], {})
            result = pump(plan, root, root / "public", client, max_submissions=2)
            self.assertEqual([request["date"] for _, request in client.submissions], ["2016-07-01", "2025-07-12"])
            self.assertEqual(result["eligible_priority_cycles"], 2)
            self.assertEqual(result["cursor_next"], 1)
            # Active priorities must not block the ordinary backlog or submit twice.
            client.jobs = [{"jobID": "new-1", "status": "accepted"}, {"jobID": "new-2", "status": "running"}]
            result = pump(plan, root, root / "public", client, max_submissions=1)
            self.assertEqual(result["skipped"]["active"], 2)
            self.assertEqual(client.submissions[-1][1]["date"], "2016-06-28")
            self.assertEqual(result["cursor_next"], 2)

    def test_case_merge_interleaves_and_preserves_existing_indices(self) -> None:
        class Availability:
            def available_steps(self, model, cycle):
                return [] if model == "tigge-imd" and cycle.year < 2020 else list(range(0, 25, 6))

        original = {"models": ["tigge-ecmwf"], "cycles": [
            {"model": "tigge-ecmwf", "cycle": "2016070100", "horizon_hours": 24}
        ]}
        cases = [
            dict(name="INCOMPASS", start="2016063012", end="2016070112", anchor="2016070100"),
            dict(name="India2025", start="2025071112", end="2025071212", anchor="2025071200"),
        ]
        result = merge_cases(original, cases, ["tigge-imd", "tigge-ecmwf"], Availability())
        self.assertEqual(result["cycles"][0]["cycle"], original["cycles"][0]["cycle"])
        self.assertNotIn("priority_rank", original["cycles"][0])
        ranked = sorted(result["cycles"], key=lambda item: item["priority_rank"])
        self.assertEqual([(item["model"], item["cycle"]) for item in ranked[:4]], [
            ("tigge-ecmwf", "2016070100"), ("tigge-imd", "2025071200"),
            ("tigge-ecmwf", "2016063012"), ("tigge-ecmwf", "2025071200"),
        ])
        again = merge_cases(result, cases, ["tigge-imd", "tigge-ecmwf"], Availability())
        self.assertEqual(again["cycles"], result["cycles"])
        self.assertEqual(len(result["cycles"]), 9)

    def test_ecds_request_contains_one_complete_cycle(self) -> None:
        adapter = TiggeAdapter("tigge-imd", workers=1)
        request = adapter.ecds_request(
            datetime(2023, 7, 1, tzinfo=UTC),
            list(range(0, adapter.centre.maximum_horizon_hours + 1, 6)),
        )
        self.assertEqual(request["origin"], adapter.centre.archive_origin)
        self.assertEqual(request["levtype"], ["pl", "sfc"])
        self.assertEqual(request["levelist"], "500/700/850")
        self.assertEqual(request["type"], list(adapter.centre.forecast_types))
        self.assertTrue({"131", "132", "151", "165", "166", "228"}.issubset(set(request["param"].split("/"))))

    def test_pump_respects_account_capacity_and_deduplicates_active_cycle(self) -> None:
        now = datetime(2026, 9, 7, 10, tzinfo=UTC)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run_root = root / "run"
            public_root = root / "public"
            run_root.mkdir()
            public_root.mkdir()
            adapter = TiggeAdapter("tigge-imd", workers=1)
            horizon = adapter.centre.maximum_horizon_hours
            plan = {
                "schema": "mla-forecast-tigge-plan-v1",
                "generated_utc": "2026-09-01T00:00:00Z",
                "models": ["tigge-imd"],
                "cycles": [
                    {
                        "model": "tigge-imd",
                        "cycle": cycle,
                        "first_step_hours": 0,
                        "horizon_hours": horizon,
                        "valid_time_count": horizon // 6 + 1,
                    }
                    for cycle in ("2023090300", "2023090100", "2023083000")
                ],
            }
            plan_path = run_root / "plan.json"
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            (public_root / "manifest.json").write_text(
                json.dumps({
                    "schema": "mla-forecast-manifest-v1",
                    "tigge_archive": [{"model": "tigge-imd", "cycle": "2023090300"}],
                }),
                encoding="utf-8",
            )
            active_request = adapter.ecds_request(
                datetime(2023, 9, 1, tzinfo=UTC), list(range(0, horizon + 1, 6))
            )
            client = FakeClient(
                [
                    {"jobID": "active-target", "status": "running"},
                    {"jobID": "active-other", "status": "accepted", "processID": "other-ecds-dataset"},
                ],
                {
                    "active-target": {
                        "collection-id": "tigge-forecasts",
                        "request": active_request,
                    },
                    "active-other": {
                        "collection-id": "reanalysis-era5-single-levels",
                        "request": {},
                    },
                },
            )
            (run_root / "ecds-submit-state.json").write_text(
                json.dumps({
                    "schema": "mla-ecds-tigge-submit-state-v1",
                    "attempts": [{
                        "model": "tigge-imd",
                        "cycle": "2023090100",
                        "job_id": "active-target",
                        "submitted_utc": "2026-09-07T09:00:00Z",
                        "status": "accepted",
                    }],
                    "events": [],
                }),
                encoding="utf-8",
            )
            summary = pump(
                plan_path,
                run_root,
                public_root,
                client,
                capacity=3,
                now=now,
            )
            self.assertEqual(summary["account_active_jobs"], 2)
            self.assertEqual(summary["account_queued_jobs"], 1)
            self.assertEqual(summary["active_selected_cycles"], 1)
            self.assertEqual(summary["submitted"], 1)
            self.assertEqual(summary["skipped"]["published"], 1)
            self.assertEqual(summary["skipped"]["active"], 1)
            self.assertEqual(client.submissions[0][0], "tigge-forecasts")
            self.assertEqual(client.submissions[0][1]["date"], "2023-08-30")
            self.assertEqual(client.job_kwargs["status"], ["accepted", "running"])
            state = json.loads((run_root / "ecds-submit-state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["attempts"][-1]["job_id"], "new-1")


class TiggeQueueSafetyTests(unittest.TestCase):
    now = datetime(2026, 10, 22, 8, tzinfo=UTC)
    quota_message = "The number of queued requests per user for ECDS datasets is limited to $value."

    def test_confirmed_expired_success_is_retried_before_backlog(self):
        self.save([self.attempt(status="successful")])
        (self.root / "ecds-recovery.json").write_text(json.dumps({"records": [{
            "model": "tigge-imd", "cycle": "2025071200", "job_id": "old", "result_expired": True,
        }]}))
        client = FakeClient([], {})
        result = self.run_pump(client, max_submissions=1, initial_cursor=1, max_attempts_per_cycle=1)
        self.assertEqual(result["expired_results"], 1)
        self.assertEqual(result["submitted"], 1)
        self.assertEqual(result["skipped"]["remote_success"], 0)
        self.assertEqual(client.submissions[0][1]["date"], "2025-07-12")
        self.assertEqual(client.submissions[0][1]["time"], "00:00:00")

    def test_old_expired_result_does_not_duplicate_new_success(self):
        self.save([self.attempt(job_id="old", status="successful"),
                   self.attempt(job_id="new-success", status="successful")])
        (self.root / "ecds-recovery.json").write_text(json.dumps({"records": [{
            "model": "tigge-imd", "cycle": "2025071200", "job_id": "old", "result_expired": True,
        }]}))
        result = self.run_pump(FakeClient([], {}), max_submissions=0)
        self.assertEqual(result["skipped"]["remote_success"], 1)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.plan = self.root / "plan.json"
        self.state = self.root / "ecds-submit-state.json"
        self.cycles = [
            {"model": "tigge-imd", "cycle": cycle, "horizon_hours": 24, "first_step_hours": 0}
            for cycle in ["2025071200", "2025071212", "2025071300"]
        ]
        self.plan.write_text(json.dumps({"models": ["tigge-imd"], "cycles": self.cycles}))

    def attempt(self, job_id="old", **overrides):
        return {
            "job_id": job_id, "model": "tigge-imd", "cycle": "2025071200",
            "submitted_utc": iso_z(self.now - timedelta(hours=1)),
            "status": "accepted", **overrides,
        }

    def save(self, attempts, **extra):
        self.state.write_text(json.dumps({
            "schema": "mla-ecds-tigge-submit-state-v1", "attempts": attempts, **extra,
        }))

    def run_pump(self, client, **kwargs):
        kwargs.setdefault("now", self.now)
        return pump(self.plan, self.root, self.root / "public", client,
                    receipt_loader=client.get_receipt, **kwargs)

    def test_account_capacity_includes_other_datasets_and_every_page(self):
        client = FakeClient([
            {"jobID": str(i), "status": "accepted", "processID": "other-ecds-dataset"}
            for i in range(3)
        ], {})
        client.page_size = 1
        result = self.run_pump(client, capacity=3)
        self.assertEqual(result["account_queued_jobs"], 3)
        self.assertTrue(result["queue_full"])
        self.assertEqual(result["available_slots"], 0)
        self.assertEqual(client.submissions, [])

    def test_running_jobs_do_not_consume_queued_allowance(self):
        client = FakeClient([
            {"jobID": "running", "status": "running", "processID": "other-ecds-dataset"},
            {"jobID": "queued", "status": "accepted", "processID": "other-ecds-dataset"},
        ], {})
        result = self.run_pump(client, capacity=2)
        self.assertEqual(result["account_active_jobs"], 2)
        self.assertEqual(result["submitted"], 1)

    def test_sequential_waits_for_any_account_job(self):
        for status in ("accepted", "running"):
            with self.subTest(status=status):
                client = FakeClient([{"jobID": "other", "status": status,
                                      "processID": "other-ecds-dataset"}], {})
                result = self.run_pump(client, capacity=20, sequential=True)
                self.assertEqual(result["available_slots"], 0)
                self.assertEqual(result["submitted"], 0)
                self.assertEqual(client.submissions, [])

    def test_sequential_submits_one_when_account_is_idle(self):
        client = FakeClient([], {})
        result = self.run_pump(client, capacity=20, sequential=True)
        self.assertEqual(result["available_slots"], 1)
        self.assertEqual(result["submitted"], 1)
        self.assertEqual(len(client.submissions), 1)

    def test_delayed_quota_rejection_is_recorded_and_pauses_other_submissions(self):
        self.save([self.attempt()])
        client = FakeClient([
            {"jobID": "old", "status": "rejected", "finished": iso_z(self.now)},
        ], {"old": {"traceback": self.quota_message, "finished-at": iso_z(self.now)}})
        result = self.run_pump(client)
        saved = json.loads(self.state.read_text())
        self.assertEqual(saved["attempts"][0]["status"], "rejected")
        self.assertEqual(saved["attempts"][0]["failure_kind"], "queue_limit")
        self.assertEqual(result["attempt_status_counts"], {"rejected": 1})
        self.assertEqual(result["unpublished_cycle_outcomes"], {"rejected": 1})
        self.assertEqual(result["queue_rejected_attempts"], 1)
        self.assertTrue(result["queue_backoff_active"])
        self.assertEqual(client.submissions, [])
        # Re-reading the same rejection must not move the cooldown forward.
        later = self.run_pump(client, now=self.now + timedelta(minutes=15))
        self.assertEqual(result["queue_backoff_until_utc"], later["queue_backoff_until_utc"])

    def test_old_quota_rejections_retry_without_exhausting_attempt_budget(self):
        self.save([self.attempt()])
        finished = iso_z(self.now - timedelta(hours=1))
        client = FakeClient([{"jobID": "old", "status": "rejected", "finished": finished}],
                            {"old": {"traceback": self.quota_message, "finished-at": finished}})
        result = self.run_pump(client, max_attempts_per_cycle=1, max_submissions=1)
        self.assertFalse(result["queue_backoff_active"])
        self.assertEqual(result["skipped"]["attempt_limit"], 0)
        self.assertEqual(result["submitted"], 1)
        self.assertEqual(client.submissions[0][1]["date"], "2025-07-12")

    def test_terminal_success_is_not_resubmitted_before_harvest(self):
        self.save([self.attempt(submitted_utc="2026-10-01T00:00:00Z")])
        client = FakeClient([{"jobID": "old", "status": "successful"}], {})
        result = self.run_pump(client, max_submissions=0)
        self.assertEqual(result["skipped"]["remote_success"], 1)
        self.assertEqual(result["attempt_status_counts"], {"successful": 1})

    def test_history_pagination_reconciles_older_failure(self):
        self.save([self.attempt()])
        client = FakeClient([
            {"jobID": "other", "status": "successful"},
            {"jobID": "old", "status": "rejected", "finished": iso_z(self.now)},
        ], {"old": {"traceback": self.quota_message}})
        client.page_size = 1
        result = self.run_pump(client)
        self.assertEqual(result["queue_rejected_attempts"], 1)

    def test_immediate_rejection_stops_batch_and_is_not_counted_as_accepted(self):
        client = FakeClient([], {"new-1": {"traceback": self.quota_message}})
        client.submit_payload = {"status": "rejected"}
        result = self.run_pump(client)
        self.assertEqual(len(client.submissions), 1)
        self.assertEqual(result["submission_attempts"], 1)
        self.assertEqual(result["submitted"], 0)
        self.assertEqual(result["rejected_submissions"], 1)
        self.assertTrue(result["submission_errors"])
        self.assertTrue(result["queue_backoff_active"])
        self.assertEqual(json.loads(self.state.read_text())["attempts"][0]["status"], "rejected")

    def test_http_quota_error_also_sets_persistent_cooldown(self):
        client = FakeClient([], {})
        with patch.object(client, "submit", side_effect=RuntimeError(self.quota_message)) as submit:
            result = self.run_pump(client)
        self.assertEqual(submit.call_count, 1)
        self.assertTrue(result["queue_backoff_active"])
        self.assertTrue(result["submission_errors"])

    def test_accept_then_reject_stops_remaining_batch_and_keeps_both_ids(self):
        client = FakeClient([], {"second": {"traceback": self.quota_message}})
        with patch.object(client, "submit", side_effect=[
            FakeRemote("first", {"status": "accepted"}),
            FakeRemote("second", {"status": "rejected"}),
        ]) as submit:
            result = self.run_pump(client)
        self.assertEqual(submit.call_count, 2)
        self.assertEqual(result["submitted"], 1)
        self.assertEqual(result["rejected_submissions"], 1)
        self.assertEqual([a["job_id"] for a in json.loads(self.state.read_text())["attempts"]],
                         ["first", "second"])

    def test_new_rejection_with_unavailable_receipt_still_stops_and_backs_off(self):
        client = FakeClient([], {})
        client.submit_payload = {"status": "rejected"}
        result = self.run_pump(client)
        self.assertEqual(len(client.submissions), 1)
        self.assertTrue(result["queue_backoff_active"])
        self.assertEqual(result["failure_details_pending"], 1)
        self.assertTrue(result["submission_errors"])

    def test_request_id_is_saved_before_status_read(self):
        client = FakeClient([], {})
        state_path = self.state

        class CheckingRemote:
            request_id = "checkpointed"

            @property
            def json(self):
                saved = json.loads(state_path.read_text())
                assert saved["attempts"][-1]["job_id"] == self.request_id
                return {"status": "accepted"}

        with patch.object(client, "submit", return_value=CheckingRemote()):
            result = self.run_pump(client, max_submissions=1)
        self.assertEqual(result["submitted"], 1)

    def test_failure_summary_omits_signed_urls(self):
        client = FakeClient([], {"new-1": {"traceback": self.quota_message +
                            " https://example.invalid/result?token=not-for-logs"}})
        client.submit_payload = {"status": "rejected"}
        result = self.run_pump(client)
        self.assertNotIn("not-for-logs", json.dumps(result))
        self.assertNotIn("not-for-logs", self.state.read_text())
        self.assertEqual(result["queue_rejected_attempts"], 1)

    def test_status_check_failure_keeps_request_id_and_stops_batch(self):
        client = FakeClient([], {})
        client.submit_payload = RuntimeError("status service unavailable")
        result = self.run_pump(client)
        self.assertEqual(len(client.submissions), 1)
        self.assertEqual(result["submitted"], 0)
        self.assertTrue(result["submission_errors"])
        saved = json.loads(self.state.read_text())
        self.assertEqual(saved["attempts"][0]["job_id"], "new-1")
        self.assertEqual(saved["attempts"][0]["status"], "unconfirmed")

    def test_missing_recent_remote_job_is_visible_and_not_duplicated(self):
        self.save([self.attempt()])
        result = self.run_pump(FakeClient([], {}), max_submissions=0)
        self.assertEqual(result["skipped"]["unconfirmed"], 1)
        self.assertEqual(result["attempt_status_counts"], {"unknown": 1})

    def test_old_expired_job_id_does_not_block_cycle_forever(self):
        self.save([self.attempt(submitted_utc="2026-10-01T00:00:00Z")])
        client = FakeClient([], {})
        result = self.run_pump(client, max_submissions=1)
        self.assertEqual(result["skipped"]["unconfirmed"], 0)
        self.assertEqual(result["submitted"], 1)
        self.assertEqual(client.submissions[0][1]["date"], "2025-07-12")

    def test_non_quota_failures_keep_retry_budget_and_failure_cooldown(self):
        self.save([self.attempt()])
        client = FakeClient([{"jobID": "old", "status": "failed", "finished": iso_z(self.now)}],
                            {"old": {"traceback": "Invalid requested field"}})
        result = self.run_pump(client, max_attempts_per_cycle=1, max_submissions=0)
        self.assertEqual(result["skipped"]["failure_cooldown"], 1)
        result = self.run_pump(client, max_attempts_per_cycle=1, max_submissions=0,
                               now=self.now + timedelta(hours=37))
        self.assertEqual(result["skipped"]["attempt_limit"], 1)
        self.assertFalse(result["queue_backoff_active"])

    def test_receipt_failure_is_reported_without_losing_rejected_status(self):
        self.save([self.attempt()])
        client = FakeClient([{"jobID": "old", "status": "rejected"}], {})
        result = self.run_pump(client)
        self.assertEqual(result["attempt_status_counts"], {"rejected": 1})
        self.assertEqual(result["failure_details_pending"], 1)
        self.assertEqual(len(result["reconciliation_errors"]), 1)
        self.assertTrue(result["queue_backoff_active"])
        self.assertEqual(client.submissions, [])

    def test_empty_rejection_reason_remains_pending_and_backs_off(self):
        self.save([self.attempt()])
        client = FakeClient([{"jobID": "old", "status": "rejected"}], {"old": {}})
        result = self.run_pump(client)
        self.assertEqual(result["failure_details_pending"], 1)
        self.assertTrue(result["reconciliation_errors"])
        self.assertTrue(result["queue_backoff_active"])
        self.assertEqual(client.submissions, [])

    def test_dry_run_reconciles_but_neither_submits_nor_changes_state(self):
        self.save([self.attempt()])
        before = self.state.read_bytes()
        client = FakeClient([{"jobID": "old", "status": "rejected"}],
                            {"old": {"traceback": self.quota_message}})
        result = self.run_pump(client, dry_run=True)
        self.assertEqual(result["queue_rejected_attempts"], 1)
        self.assertEqual(before, self.state.read_bytes())
        self.assertEqual(client.submissions, [])

    def test_failure_receipts_are_bounded_and_active_jobs_never_wait(self):
        self.save([self.attempt("one"), self.attempt("two", cycle="2025071212"),
                   self.attempt("active", cycle="2025071300")])
        client = FakeClient([
            {"jobID": "one", "status": "rejected"},
            {"jobID": "two", "status": "rejected"},
            {"jobID": "active", "status": "running"},
        ], {"one": {"traceback": self.quota_message}})
        with patch.object(client, "get_receipt", wraps=client.get_receipt) as receipts:
            result = self.run_pump(client, max_failure_details=1)
        self.assertEqual(receipts.call_count, 1)
        self.assertEqual(receipts.call_args.args, ("one",))
        self.assertEqual(result["failure_details_pending"], 1)
        self.assertEqual(result["skipped"]["active"], 1)

    def test_backoff_increases_but_is_capped_and_stale_events_do_not_extend_it(self):
        state = {}
        for n, expected in enumerate([30, 60, 120, 240, 240]):
            _queue_backoff(state, self.now + timedelta(minutes=n))
            self.assertEqual(state["queue_backoff"]["delay_minutes"], expected)
        before = dict(state["queue_backoff"])
        _queue_backoff(state, self.now)
        self.assertEqual(state["queue_backoff"], before)
        _queue_backoff(state, self.now + timedelta(hours=7))
        self.assertEqual(state["queue_backoff"]["delay_minutes"], 30)

    def test_pagination_failure_is_closed_not_an_empty_queue(self):
        client = FakeClient([], {})
        page = FakeJobs([{"jobID": "same", "status": "accepted"}])
        page.next = page
        with patch.object(client, "get_jobs", return_value=page):
            with self.assertRaisesRegex(RuntimeError, "no progress"):
                self.run_pump(client)
        self.assertEqual(client.submissions, [])

    def test_invalid_account_listing_is_not_treated_as_free_capacity(self):
        client = FakeClient([], {})
        page = FakeJobs([])
        page.json = {"unexpected": []}
        with patch.object(client, "get_jobs", return_value=page):
            with self.assertRaisesRegex(RuntimeError, "invalid account job listing"):
                _job_payload(client)


if __name__ == "__main__":
    unittest.main()
