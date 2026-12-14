"""Recover a scheduled, same-day 00/12 UTC pair as two independent TIGGE cycles."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from contextlib import ExitStack
from pathlib import Path

import requests
from eccodes import CodesInternalError, codes_get, codes_get_message, codes_grib_new_from_file, codes_release

from .forecast_core import parse_cycle
from .sources import MODEL_DEFINITIONS, TIGGE_CENTRES, TiggeAdapter
from .tigge_inputs import retain_grib


def paired_jobs(run_root: Path, pending_ids: set[str], wanted_models: set[str]) -> dict[str, dict]:
    """Never consume unrelated account-wide multi-cycle retrievals or probes."""
    path = run_root / "ecds-submit-state.json"
    if not pending_ids or not path.is_file():
        return {}
    return {
        attempt["job_id"]: attempt for attempt in json.loads(path.read_text())["attempts"]
        if attempt.get("pair_cycles") and attempt.get("job_id") in pending_ids
        and attempt.get("model") in wanted_models
    }


def split_grib(source: Path, targets: dict[str, Path], model: str, steps: tuple[int, ...]) -> None:
    """Split on forecast reference time and check all dynamical fields before staging."""
    centre = TIGGE_CENTRES[model]
    fields = {cycle: {} for cycle in targets}
    with ExitStack() as stack:
        outputs = {cycle: stack.enter_context(path.open("xb")) for cycle, path in targets.items()}
        stream = stack.enter_context(source.open("rb"))
        while (handle := codes_grib_new_from_file(stream)) is not None:
            try:
                hour, minute = divmod(int(codes_get(handle, "dataTime")), 100)
                cycle = f"{codes_get(handle, 'dataDate')}{hour:02d}"
                kind = str(codes_get(handle, "type"))
                step = int(codes_get(handle, "endStep"))
                if (cycle not in targets or minute or codes_get(handle, "centre") != centre.archive_origin
                        or kind not in centre.forecast_types or step not in steps):
                    raise ValueError("Unexpected reference time, centre, forecast type or lead in pair")
                number = int(codes_get(handle, "perturbationNumber")) if kind == "pf" else 0
                member = kind, number
                key = (member, step, str(codes_get(handle, "shortName")), int(codes_get(handle, "level")))
                message = codes_get_message(handle)
                digest = hashlib.sha256(message).digest()
                if fields[cycle].setdefault(key, digest) != digest:
                    raise ValueError(f"Conflicting duplicate field for {cycle} {key}")
                outputs[cycle].write(message)
            finally:
                codes_release(handle)
    if sum(path.stat().st_size for path in targets.values()) != source.stat().st_size:
        raise ValueError("TIGGE pair contains unreadable bytes")
    required = [("msl", 0), ("10u", 10), ("10v", 10)]
    required.extend((parameter, level) for level in (500, 700, 850) for parameter in ("u", "v"))
    for cycle, keys in fields.items():
        members = {key[0] for key in keys}
        if (len(members) != MODEL_DEFINITIONS[model].expected_members
                or {kind for kind, number in members} != set(centre.forecast_types)):
            raise ValueError(f"Incomplete ensemble for {model} {cycle}")
        for member in members:
            for step in steps:
                if any((member, step, name, level) not in keys for name, level in required):
                    raise ValueError(f"Incomplete fields for {model} {cycle} {member} +{step}")


def recover_pair(attempt: dict, key: str, run_root: Path, cycle_steps: dict) -> list[dict]:
    from .recover_tigge_jobs import (
        JOBS_URL, checksum, download_asset, get_json, iso_z, parse_utc, result_metadata,
    )

    model, cycles, job_id = attempt["model"], attempt["pair_cycles"], attempt["job_id"]
    day = cycles[0][:8]
    if cycles != [day + "00", day + "12"]:
        raise ValueError("Unrecognised TIGGE pair")
    steps = cycle_steps[model, cycles[0]]
    if steps != cycle_steps[model, cycles[1]]:
        raise ValueError("Paired cycles have different forecast leads")
    adapter = TiggeAdapter(model, workers=1)
    requests = {cycle: adapter.ecds_request(parse_cycle(cycle), steps) for cycle in cycles}
    receipt = get_json(f"{JOBS_URL}/{job_id}/receipt", key)
    finish = receipt.get("finished-at")
    available = finish or receipt.get("updated-at") or receipt["created-at"]
    common = {
        "job_id": job_id, "model": model, "pair_cycles": cycles,
        "created_utc": iso_z(parse_utc(receipt["created-at"])),
        "finished_utc": iso_z(parse_utc(finish)) if finish else None,
        "result_available_utc": iso_z(parse_utc(available)),
        "first_step_hours": steps[0], "horizon_hours": steps[-1],
    }
    records = [dict(common, cycle=cycle, request=requests[cycle]) for cycle in cycles]
    expected = dict(requests[cycles[0]], time=["00:00:00", "12:00:00"])
    if receipt.get("collection-id") != adapter.DATASET or receipt.get("request") != expected:
        return [dict(record, pair_invalid="Unexpected paired receipt") for record in records]
    asset = result_metadata(dict(common), key)
    if asset.get("result_expired"):
        return [dict(record, result_expired=True) for record in records]
    if not asset.get("checksum") or not asset.get("size"):
        return [dict(record, pair_invalid="No pair checksum or size") for record in records]
    cache = run_root / "raw-tigge"
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".pair-", dir=cache) as tmp:
        source = Path(tmp) / "both.grib"
        targets = {cycle: Path(tmp) / f"{cycle}.grib" for cycle in cycles}
        try:
            download_asset(asset, source)
        except requests.HTTPError as error:
            if error.response is not None and error.response.status_code in (404, 410):
                return [dict(record, result_expired=True) for record in records]
            raise
        try:
            split_grib(source, targets, model, steps)
        except (ValueError, CodesInternalError) as error:
            return [dict(record, pair_invalid=str(error)) for record in records]
        for record in records:
            cycle = record["cycle"]
            path = targets[cycle]
            record.update(
                size=path.stat().st_size, checksum=checksum(path),
                pair_checksum=asset["checksum"], pair_size=asset["size"],
                pair_checksum_algorithm=asset.get("checksum_algorithm", "md5"),
            )
            record["retained_path"] = str(retain_grib(
                path, model, cycle, request=record["request"], receipt=record,
            ))
        for record in records:
            cycle = record["cycle"]
            target = cache / model / cycle / "all.grib"
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                if checksum(target) != record["checksum"]:
                    raise RuntimeError(f"Refusing to overwrite a different cycle at {target}")
            else:
                os.link(targets[cycle], target)
    return records
