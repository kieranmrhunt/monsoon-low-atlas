#!/usr/bin/env python3
"""Keep the ECDS TIGGE queue full without waiting on Slurm workers.

The ECDS request is submitted once and its job identifier is recorded.  A
separate recovery job polls successful receipts, downloads staged GRIB data,
and hands it to the normal forecast processor.  This process deliberately does
no remote waiting and normally exits in seconds.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from .forecast_core import ManifestLock, atomic_write_json, iso_z, parse_cycle
from .recover_tigge_jobs import (
    JOBS_URL,
    credentials,
    get_json,
    staged_cycle_complete,
)
from .sources import TiggeAdapter, tigge_archive_provider
from .tigge_batching import batch_days, companions
from .tigge_pairs import batch_request
from .update import read_manifest


SCHEMA = "mla-ecds-tigge-submit-state-v1"
ACTIVE_STATUSES = {"accepted", "running"}
TERMINAL_FAILURES = {"failed", "rejected"}
TERMINAL_STATUSES = TERMINAL_FAILURES | {"successful", "dismissed", "deleted"}
ReceiptLoader = Callable[[str], dict[str, Any]]


def _load_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    if not path.is_file():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def _job_payload(
    client: Any,
    statuses: set[str] = ACTIVE_STATUSES,
    *,
    wanted_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Read complete account-wide pages, without waiting for any job to finish."""
    page = client.get_jobs(
        limit=1000,
        sortby="-created",
        status=sorted(statuses),
    )
    output: dict[str, dict[str, Any]] = {}
    for _ in range(100):
        payload = page.json
        if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
            raise RuntimeError("ECDS returned an invalid account job listing; refusing to submit")
        jobs = payload["jobs"]
        if not jobs:
            return list(output.values())
        before = len(output)
        for job in jobs:
            if not isinstance(job, dict) or not job.get("jobID"):
                raise RuntimeError("ECDS returned a job without an ID; refusing to submit")
            output[str(job["jobID"])] = dict(job)
        if len(output) == before:
            raise RuntimeError("ECDS job pagination made no progress; refusing to submit")
        if wanted_ids is not None and wanted_ids.issubset(output):
            return list(output.values())
        page = page.next
        if page is None:
            return list(output.values())
    raise RuntimeError("ECDS job listing exceeded the page limit; refusing to submit")


def _safe_error(value: Any) -> str:
    # Remote tracebacks can contain signed download URLs. They do not belong
    # in the local scheduler summary or Slurm stdout.
    return re.sub(r"https?://\S+", "[URL omitted]", str(value))[:2000]


def _update_status(attempt: dict[str, Any], job: dict[str, Any], now: datetime) -> None:
    status = str(job.get("status", "unknown")).lower()
    attempt["status"] = status
    attempt["status_checked_utc"] = iso_z(now)
    finished = _parse_time(job.get("finished") or job.get("updated"))
    if status in TERMINAL_STATUSES:
        attempt.setdefault("finished_utc", iso_z(finished or now))


def _failure_detail(attempt: dict[str, Any], receipt: dict[str, Any]) -> None:
    message = _safe_error(receipt.get("traceback") or receipt.get("message") or "")
    if not message:
        raise ValueError("ECDS terminal receipt has no failure reason")
    attempt["failure_message"] = message
    attempt["failure_kind"] = (
        "queue_limit" if TiggeAdapter._is_queue_limit_error(RuntimeError(message))
        else "remote_failure"
    )
    finished = _parse_time(receipt.get("finished-at") or receipt.get("updated-at"))
    if finished:
        attempt["finished_utc"] = iso_z(finished)


def _queue_backoff(state: dict[str, Any], rejected_at: datetime) -> None:
    """One cooldown per rejection batch; historical receipts cannot extend it."""
    previous = state.get("queue_backoff", {})
    last = _parse_time(previous.get("last_rejection_utc"))
    if last and rejected_at <= last:
        return
    streak = int(previous.get("streak", 0)) if last and rejected_at - last < timedelta(hours=6) else 0
    minutes = min(240, 30 * 2 ** min(streak, 3))
    state["queue_backoff"] = {
        "last_rejection_utc": iso_z(rejected_at),
        "until_utc": iso_z(rejected_at + timedelta(minutes=minutes)),
        "streak": streak + 1,
        "delay_minutes": minutes,
    }


def _reconcile_attempts(
    client: Any,
    state: dict[str, Any],
    active_jobs: list[dict[str, Any]],
    now: datetime,
    receipt_loader: ReceiptLoader | None,
    max_failure_details: int,
    *,
    retry_after_hours: float = 36.0,
) -> list[dict[str, str]]:
    """Record terminal outcomes, including asynchronous quota rejections."""
    by_id = {str(job["jobID"]): job for job in active_jobs}
    retry_after = timedelta(hours=retry_after_hours)
    unresolved: set[str] = set()
    for attempt in state.get("attempts", []):
        job_id = str(attempt.get("job_id") or "")
        if not job_id or job_id in by_id or attempt.get("status") in TERMINAL_STATUSES:
            continue
        if attempt.get("status") == "unknown":
            # Check once at the retry boundary before retiring a missing ID.
            # The account-wide active listing can still revive it on any pass.
            submitted = _parse_time(attempt.get("submitted_utc"))
            checked = _parse_time(attempt.get("status_checked_utc"))
            if submitted and checked and submitted + retry_after <= checked <= now:
                continue
        unresolved.add(job_id)
    if unresolved:
        by_id.update({
            str(job["jobID"]): job
            for job in _job_payload(client, TERMINAL_FAILURES | {"successful"}, wanted_ids=unresolved)
        })
    errors: list[dict[str, str]] = []
    pending: dict[str, list[dict[str, Any]]] = {}
    for attempt in state.get("attempts", []):
        job_id = str(attempt.get("job_id", ""))
        if job_id in by_id:
            _update_status(attempt, by_id[job_id], now)
        elif job_id in unresolved:
            # Missing from a complete listing is not evidence of success or
            # failure. Keep it visible; the normal retry delay below protects
            # recent submissions while allowing expired job IDs to be retried.
            attempt.update(status="unknown", status_checked_utc=iso_z(now))
        if attempt.get("status") in TERMINAL_FAILURES and not attempt.get("failure_kind"):
            pending.setdefault(job_id, []).append(attempt)
    if receipt_loader and pending:
        # Direct terminal receipts only: SDK get_receipt() waits on active jobs
        # and raises before returning a rejected receipt.
        with ThreadPoolExecutor(max_workers=4) as executor:
            futures = {
                executor.submit(receipt_loader, job_id): job_id
                for job_id in list(pending)[:max_failure_details]
            }
            for future in as_completed(futures):
                job_id = futures[future]
                try:
                    receipt = future.result()
                    for attempt in pending[job_id]:
                        _failure_detail(attempt, receipt)
                except Exception as error:
                    code = getattr(getattr(error, "response", None), "status_code", None)
                    if code in {404, 410}:
                        # An old receipt can disappear when ECDS prunes its history.
                        # Retry recent misses through the retry and quota windows.
                        for attempt in pending[job_id]:
                            finished = _parse_time(attempt.get("finished_utc"))
                            if finished and now - finished >= max(retry_after, timedelta(hours=6)):
                                attempt["failure_kind"] = "receipt_unavailable"
                    errors.append({"job_id": job_id, "message": _safe_error(error)})
    queue_failures = [
        a for a in state.get("attempts", [])
        if a.get("failure_kind") == "queue_limit"
        or (a.get("status") == "rejected"
            and (not a.get("failure_kind") or a["failure_kind"] == "receipt_unavailable"))
    ]
    if queue_failures:
        # A known rejection with an unavailable receipt is also a reason to
        # stop submitting, not proof that more account capacity is available.
        _queue_backoff(state, max(
            _parse_time(a.get("finished_utc")) or _parse_time(a.get("submitted_utc")) or now
            for a in queue_failures
        ))
    return errors


def _active_remote_cycles(
    jobs: list[dict[str, Any]],
    state: dict[str, Any],
) -> set[tuple[str, str]]:
    active_ids = {
        str(job.get("jobID", ""))
        for job in jobs
        if str(job.get("status", "")).lower() in ACTIVE_STATUSES
    }
    return {
        (str(record.get("model", "")), str(record.get("cycle", "")))
        for record in state.get("attempts", [])
        if str(record.get("job_id", "")) in active_ids
        and record.get("model")
        and record.get("cycle")
    }


def _ordered_cycles(plan_path: Path, plan: dict[str, Any], wanted_models: set[str]) -> list[dict[str, Any]]:
    cycles = [
        dict(item)
        for item in plan.get("cycles", [])
        if str(item.get("model", "")) in wanted_models
    ]
    queue_path = plan_path.parent / "jobs.tsv"
    if not queue_path.is_file():
        return cycles
    by_key = {(str(item["model"]), str(item["cycle"])): item for item in cycles}
    ordered: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for line in queue_path.read_text(encoding="utf-8").splitlines():
        fields = line.split("\t")
        if len(fields) < 3:
            continue
        key = (fields[1], fields[2])
        item = by_key.get(key)
        if item is not None and key not in seen:
            ordered.append(item)
            seen.add(key)
    ordered.extend(item for item in cycles if (str(item["model"]), str(item["cycle"])) not in seen)
    return ordered


def _public_cycles(public_root: Path) -> set[tuple[str, str]]:
    manifest_path = public_root / "manifest.json"
    if not manifest_path.is_file():
        return set()
    manifest = read_manifest(manifest_path)
    return {
        (str(item.get("model", "")), str(item.get("cycle", "")))
        for item in manifest.get("tigge_archive", [])
        if item.get("model") and item.get("cycle")
    }


def _recovery_status(records: list[dict]) -> tuple[set[tuple[str, str]], set[str], set[str]]:
    recovered = {
        (str(item["model"]), str(item["cycle"])) for item in records
        if item.get("model") and item.get("cycle")
        and not item.get("result_expired") and not item.get("pair_invalid")
    }
    expired = {str(item["job_id"]) for item in records if item.get("job_id") and item.get("result_expired")}
    invalid = {str(item["job_id"]) for item in records if item.get("job_id") and item.get("pair_invalid")}
    return recovered, expired, invalid


def _raw_cache_exists(run_root: Path, key: tuple[str, str]) -> bool:
    model, cycle = key
    return (run_root / "raw-tigge" / model / cycle / "all.grib").is_file()


def _parse_time(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _latest_attempts(state: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    output: dict[tuple[str, str], dict[str, Any]] = {}
    for record in state.get("attempts", []):
        key = (str(record.get("model", "")), str(record.get("cycle", "")))
        if all(key):
            output[key] = record
    return output


def _steps(item: dict[str, Any]) -> list[int]:
    first = int(item.get("first_step_hours", 0))
    last = int(item["horizon_hours"])
    if first < 0 or last < first or first % 6 or last % 6:
        raise ValueError(f"invalid TIGGE lead range for {item.get('model')} {item.get('cycle')}")
    values = list(range(first, last + 1, 6))
    expected = int(item.get("valid_time_count", len(values)))
    if len(values) != expected:
        raise ValueError(
            f"non-contiguous TIGGE lead range for {item.get('model')} {item.get('cycle')}: "
            f"planned {expected}, constructed {len(values)}"
        )
    return values


def _pair_for_trial(
    item: dict, candidates: list[dict], plan: dict, state: dict, latest: dict,
) -> dict | None:
    """Allow one explicit same-day trial. Any retry goes through the single-cycle path."""
    trial = plan.get("pair_trial")
    model, cycle = item["model"], item["cycle"]
    if (trial != {"model": model, "date": cycle[:8]}
            or trial in state.get("pair_trials", [])
            or cycle[-2:] not in ("00", "12")
            or (model, cycle) in latest):
        return None
    other = cycle[:8] + ("12" if cycle.endswith("00") else "00")
    if (model, other) in latest:
        return None
    for peer in candidates:
        if peer["model"] == model and peer["cycle"] == other and _steps(peer) == _steps(item):
            return peer
    return None


def pump(
    plan_path: Path,
    run_root: Path,
    public_root: Path,
    client: Any,
    *,
    state_path: Path | None = None,
    capacity: int = 20,
    max_submissions: int | None = None,
    retry_after_hours: float = 36.0,
    max_attempts_per_cycle: int = 6,
    initial_cursor: int = 0,
    now: datetime | None = None,
    dry_run: bool = False,
    receipt_loader: ReceiptLoader | None = None,
    max_failure_details: int = 40,
    sequential: bool = False,
) -> dict[str, Any]:
    if capacity < 1:
        raise ValueError("capacity must be positive")
    if retry_after_hours <= 0:
        raise ValueError("retry-after-hours must be positive")
    if max_attempts_per_cycle < 1:
        raise ValueError("max-attempts-per-cycle must be positive")
    if max_failure_details < 0:
        raise ValueError("max-failure-details cannot be negative")
    now = (now or datetime.now(UTC)).astimezone(UTC)
    run_root = run_root.resolve()
    state_path = (state_path or run_root / "ecds-submit-state.json").resolve()
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    wanted_models = {str(value) for value in plan.get("models", [])}
    if not wanted_models:
        raise ValueError(f"TIGGE plan has no models: {plan_path}")
    cycles = _ordered_cycles(plan_path, plan, wanted_models)
    if not cycles:
        raise ValueError(f"TIGGE plan has no cycles for selected models: {plan_path}")
    if initial_cursor < 0:
        raise ValueError("initial-cursor cannot be negative")
    state_exists = state_path.is_file()
    state = _load_json(
        state_path,
        {"schema": SCHEMA, "attempts": [], "events": []},
    )
    if state.get("schema") != SCHEMA:
        raise ValueError(f"unsupported TIGGE submission state: {state_path}")

    jobs = _job_payload(client)
    active_jobs = [
        job for job in jobs
        if str(job.get("status", "")).lower() in ACTIVE_STATUSES
    ]
    reconciliation_errors = _reconcile_attempts(
        client, state, active_jobs, now, receipt_loader, max_failure_details,
        retry_after_hours=retry_after_hours,
    )
    active_cycles = _active_remote_cycles(active_jobs, state)

    public = _public_cycles(public_root)
    inventory = _load_json(run_root / "ecds-recovery.json", {}).get("records", [])
    recovered, expired_jobs, invalid_pairs = _recovery_status(inventory)
    retry_jobs = expired_jobs | invalid_pairs
    for attempt in state.get("attempts", []):
        # A later successful single replaces the failed result in the inventory.
        if attempt.get("pair_cycles") and attempt.get("job_id") in retry_jobs:
            attempt["batch_unusable"] = True
    latest = _latest_attempts(state)
    attempt_counts: dict[tuple[str, str], int] = {}
    for attempt in state.get("attempts", []):
        key = (str(attempt.get("model", "")), str(attempt.get("cycle", "")))
        # Capacity rejections never reached processing and must not exhaust a
        # model cycle's retry allowance.
        if (all(key) and attempt.get("failure_kind") != "queue_limit"
                and str(attempt.get("job_id", "")) not in retry_jobs):
            attempt_counts[key] = attempt_counts.get(key, 0) + 1

    retry_after = timedelta(hours=retry_after_hours)
    candidates: list[dict[str, Any]] = []
    skipped = {
        "published": 0,
        "other_provider": 0,
        "staged": 0,
        "raw_cache": 0,
        "remote_success": 0,
        "active": 0,
        "recent_submission": 0,
        "failure_cooldown": 0,
        "unconfirmed": 0,
        "attempt_limit": 0,
    }
    cursor = int(state.get("cursor", initial_cursor if not state_exists else 0)) % len(cycles)
    ordered = list(enumerate(cycles[cursor:], cursor)) + list(enumerate(cycles[:cursor]))
    # Explicit case studies come before the rolling backlog, independently of
    # its saved cursor. Stable sorting leaves ordinary backlog order untouched.
    ordered.sort(key=lambda pair: (
        str(latest.get((str(pair[1]["model"]), str(pair[1]["cycle"])), {}).get("job_id", "")) not in retry_jobs,
        pair[1].get("priority_rank", float("inf")),
    ))
    for plan_index, item in ordered:
        key = (str(item["model"]), str(item["cycle"]))
        if key in public:
            skipped["published"] += 1
            continue
        # The tracking adapter would discard an ECDS result for these runs.
        if tigge_archive_provider(key[0], parse_cycle(key[1])) != "ECMWF ECDS TIGGE archive":
            skipped["other_provider"] += 1
            continue
        if staged_cycle_complete(run_root, *key):
            skipped["staged"] += 1
            continue
        if _raw_cache_exists(run_root, key):
            skipped["raw_cache"] += 1
            continue
        if key in recovered:
            skipped["remote_success"] += 1
            continue
        if key in active_cycles:
            skipped["active"] += 1
            continue
        previous = latest.get(key)
        if previous:
            status = str(previous.get("status", "")).lower()
            submitted = _parse_time(previous.get("submitted_utc"))
            retryable = str(previous.get("job_id", "")) in retry_jobs
            if status == "successful" and not retryable:
                skipped["remote_success"] += 1
                continue
            if status in {"unknown", "unconfirmed"} and (not submitted or now - submitted < retry_after):
                skipped["unconfirmed"] += 1
                continue
            if status in TERMINAL_FAILURES:
                finished = _parse_time(previous.get("finished_utc")) or submitted or now
                delay = timedelta(minutes=30) if previous.get("failure_kind") == "queue_limit" else retry_after
                if now < finished + delay:
                    skipped["failure_cooldown"] += 1
                    continue
            if status not in TERMINAL_FAILURES and not retryable and submitted and now - submitted < retry_after:
                skipped["recent_submission"] += 1
                continue
        if attempt_counts.get(key, 0) >= max_attempts_per_cycle:
            skipped["attempt_limit"] += 1
            continue
        candidate = dict(item)
        candidate["_plan_index"] = plan_index
        candidates.append(candidate)

    queued_jobs = [
        job for job in active_jobs
        if str(job.get("status", "")).lower() == "accepted"
    ]
    available_slots = max(0, capacity - len(queued_jobs))
    if sequential:
        # ECDS now asks clients to wait for a request to finish before
        # submitting the next one. Count running jobs as well as queued jobs,
        # including requests from other datasets on this account.
        available_slots = min(available_slots, max(0, 1 - len(active_jobs)))
    backoff_until = _parse_time(state.get("queue_backoff", {}).get("until_utc"))
    backoff_active = bool(backoff_until and now < backoff_until)
    if backoff_active:
        available_slots = 0
    if max_submissions is not None:
        available_slots = min(available_slots, max(0, max_submissions))
    selected = candidates[:available_slots]
    partners = []
    trial = False
    if sequential and selected:
        head = selected[0]
        peer = _pair_for_trial(head, candidates, plan, state, latest)
        if peer:
            partners = [peer]
            trial = True
        elif plan.get("batch_days") and head["model"] not in state.get("batch_errors", {}):
            days = batch_days(head["model"], plan, state, inventory, public)
            if days:
                partners = companions(head, candidates, latest, days, plan["pair_trial"]["date"][:4])
    batch = sorted(row["cycle"] for row in [*selected, *partners]) if partners else []
    submitted: list[dict[str, Any]] = []
    submission_errors: list[dict[str, str]] = []
    queue_full = len(queued_jobs) >= capacity or backoff_active
    next_cursor = cursor
    if not dry_run:
        for item in selected:
            model, cycle = str(item["model"]), str(item["cycle"])
            adapter = TiggeAdapter(model, workers=1)
            request = adapter.ecds_request(parse_cycle(cycle), _steps(item))
            if partners:
                request = batch_request(request, batch)
            if trial:
                state.setdefault("pair_trials", []).append(plan["pair_trial"])
            try:
                remote = client.submit(TiggeAdapter.DATASET, request)
            except Exception as error:
                submission_errors.append({"model": model, "cycle": cycle, "message": _safe_error(error)})
                if adapter._is_queue_limit_error(error):
                    queue_full = True
                    _queue_backoff(state, now)
                    break
                if partners:
                    state.setdefault("batch_errors", {})[model] = iso_z(now)
                if "priority_rank" not in item:
                    next_cursor = (int(item["_plan_index"]) + 1) % len(cycles)
                continue
            record = {
                "model": model,
                "cycle": cycle,
                "job_id": str(remote.request_id),
                "submitted_utc": iso_z(now),
                "status": "unconfirmed",
                "horizon_hours": int(item["horizon_hours"]),
                "first_step_hours": int(item.get("first_step_hours", 0)),
                "priority_cases": item.get("priority_cases", []),
            }
            records = [record]
            if partners:
                # Preserve the original pair_cycles field in the recovery ledger.
                record["pair_cycles"] = batch
                records.extend({**record, "cycle": row["cycle"], "priority_cases": row.get("priority_cases", [])}
                               for row in partners)
            state.setdefault("attempts", []).extend(records)
            submitted.append(record)
            # A crash or failed status read must not lose the ID of a request
            # already handed to ECDS. Record it before another network call.
            atomic_write_json(state_path, state)
            try:
                _update_status(record, remote.json, now)
                if record["status"] in TERMINAL_FAILURES:
                    if receipt_loader:
                        _failure_detail(record, receipt_loader(record["job_id"]))
                    submission_errors.append({
                        "model": model, "cycle": cycle,
                        "message": record.get("failure_message") or f"ECDS request {record['status']}",
                    })
                    # Stop the batch even if the rejection reason could not be
                    # obtained. Never turn an asynchronous rejection into a
                    # stream of nominally successful submissions.
                    if record.get("failure_kind") == "queue_limit" or record["status"] == "rejected":
                        queue_full = True
                        _queue_backoff(state, now)
                    break
                if record["status"] not in ACTIVE_STATUSES | {"successful"}:
                    raise RuntimeError(f"ECDS submission status is {record['status']!r}")
            except Exception as error:
                submission_errors.append({"model": model, "cycle": cycle, "message": _safe_error(error)})
                if record["status"] == "rejected":
                    queue_full = True
                    _queue_backoff(state, now)
                break
            finally:
                for partner in records[1:]:
                    partner.update({k: v for k, v in record.items() if k not in {"cycle", "priority_cases"}})
                atomic_write_json(state_path, state)
            if "priority_rank" not in item:
                next_cursor = (int(item["_plan_index"]) + 1) % len(cycles)

    backoff_until = _parse_time(state.get("queue_backoff", {}).get("until_utc"))
    pending_outcomes = Counter(
        a.get("status", "unknown") for key, a in _latest_attempts(state).items()
        if key not in public and key not in recovered
        and a.get("status") in TERMINAL_FAILURES | {"unknown", "unconfirmed"}
    )
    summary = {
        "schema": SCHEMA,
        "generated_utc": iso_z(now),
        "plan": str(plan_path.resolve()),
        "plan_generated_utc": plan.get("generated_utc"),
        "planned_cycles": len(cycles),
        "public_cycles": len(public & {(str(item["model"]), str(item["cycle"])) for item in cycles}),
        "account_active_jobs": len(active_jobs),
        "active_selected_cycles": len(active_cycles),
        "account_queued_jobs": len(queued_jobs),
        "queue_capacity": capacity,
        "sequential": sequential,
        "available_slots": available_slots,
        "eligible_cycles": len(candidates),
        "expired_results": len(expired_jobs),
        "invalid_pair_jobs": len(invalid_pairs),
        "eligible_priority_cycles": sum("priority_rank" in item for item in candidates),
        "next_priority_cycles": [
            {**{key: item[key] for key in ("model", "cycle", "priority_rank")},
             "priority_cases": item.get("priority_cases", [])}
            for item in candidates if "priority_rank" in item
        ][:20],
        "selected_for_submission": len(selected),
        "paired_cycles": batch,
        "submitted": sum(a["status"] in ACTIVE_STATUSES | {"successful"} for a in submitted),
        "submission_attempts": len(submitted),
        "rejected_submissions": sum(a["status"] == "rejected" for a in submitted),
        "queue_full": queue_full,
        "queue_backoff_until_utc": iso_z(backoff_until) if backoff_until else None,
        "queue_backoff_active": bool(backoff_until and now < backoff_until),
        "attempt_status_counts": dict(Counter(a.get("status", "unknown") for a in state.get("attempts", []))),
        "queue_rejected_attempts": sum(a.get("failure_kind") == "queue_limit" for a in state.get("attempts", [])),
        "unpublished_cycle_outcomes": dict(pending_outcomes),
        "failure_details_pending": sum(
            a.get("status") in TERMINAL_FAILURES and not a.get("failure_kind")
            for a in state.get("attempts", [])
        ),
        "reconciliation_errors": reconciliation_errors,
        "skipped": skipped,
        "cursor_start": cursor,
        "cursor_next": next_cursor,
        "submission_errors": submission_errors,
        "dry_run": dry_run,
    }
    state.update(
        {
            "schema": SCHEMA,
            "updated_utc": summary["generated_utc"],
            "plan": summary["plan"],
            "plan_generated_utc": summary["plan_generated_utc"],
            "cursor": next_cursor,
            "last_summary": summary,
        }
    )
    state.setdefault("events", []).append(summary)
    state["events"] = state["events"][-200:]
    if not dry_run:
        atomic_write_json(state_path, state)
    return summary


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--run-root", type=Path, required=True)
    parser.add_argument("--public-root", type=Path, required=True)
    parser.add_argument("--state", type=Path)
    parser.add_argument("--credentials", type=Path, default=Path.home() / ".cdsapirc")
    parser.add_argument("--capacity", type=int, default=1)
    parser.add_argument("--max-submissions", type=int)
    parser.add_argument("--retry-after-hours", type=float, default=36.0)
    parser.add_argument("--max-attempts-per-cycle", type=int, default=6)
    parser.add_argument("--initial-cursor", type=int, default=0)
    parser.add_argument("--max-failure-details", type=int, default=40)
    parser.add_argument("--quick-if-busy", action="store_true",
                        help="Between full scans, check only for an available account slot")
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args()


def busy_between_scans(client, state_path: Path, now: datetime) -> bool:
    """Keep the 15-minute full scan. Intervening polls need only the active list."""
    previous = _parse_time(_load_json(state_path, {}).get("updated_utc"))
    if previous is None or not timedelta(0) <= now - previous < timedelta(minutes=13):
        return False
    return any(job.get("status") in ACTIVE_STATUSES for job in _job_payload(client))


def main() -> None:
    args = parse_args()
    try:
        from ecmwf.datastores import Client
    except ImportError as error:
        raise RuntimeError("ecmwf-datastores-client is required for asynchronous TIGGE submission") from error
    key = credentials(args.credentials)
    client = Client(
        url=TiggeAdapter.ECDS_URL,
        key=key,
        progress=False,
        cleanup=False,
        log_callback=lambda *_args, **_kwargs: None,
        timeout=(15, 120),
        retry_after=5,
        maximum_tries=3,
    )
    # The scheduled pump and manual repairs must not spend the same queue
    # slots or overwrite each other's request IDs. Use the NFS-safe lock.
    try:
        lock = ManifestLock(args.run_root, blocking=False)
        lock.acquire()
    except BlockingIOError:
        print("Another TIGGE submission pump is active; no requests submitted.")
        return
    with lock:
        if args.quick_if_busy and busy_between_scans(
            client, args.state or args.run_root / "ecds-submit-state.json", datetime.now(UTC)
        ):
            print("ECDS still has an active request. No submission needed.")
            return
        result = pump(
            args.plan,
            args.run_root,
            args.public_root,
            client,
            state_path=args.state,
            capacity=args.capacity,
            max_submissions=args.max_submissions,
            retry_after_hours=args.retry_after_hours,
            max_attempts_per_cycle=args.max_attempts_per_cycle,
            initial_cursor=args.initial_cursor,
            dry_run=args.dry_run,
            max_failure_details=args.max_failure_details,
            sequential=True,
            receipt_loader=lambda job_id: get_json(f"{JOBS_URL}/{job_id}/receipt", key, timeout=30),
        )
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
