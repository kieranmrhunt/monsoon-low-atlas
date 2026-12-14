"""Group complete model days after the specified ECDS pilot passes validation."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from statistics import median

from .forecast_core import parse_cycle
from .tigge_pairs import MAX_DAYS


def _seconds(row: dict) -> float | None:
    try:
        end = datetime.fromisoformat(row["finished_utc"].replace("Z", "+00:00"))
        start = datetime.fromisoformat(row["submitted_utc"].replace("Z", "+00:00"))
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    elapsed = (end - start).total_seconds()
    return elapsed if elapsed > 0 else None


def batch_days(model: str, plan: dict, state: dict, records: list[dict], public: set) -> int:
    """Double only after a faster, verified result. Back off on an invalid batch."""
    pilot = plan.get("pair_trial")
    limit = plan.get("batch_days", 0)
    if not pilot or not isinstance(limit, int) or not 1 <= limit <= MAX_DAYS:
        return 0
    year = pilot["date"][:4]
    attempts = [a for a in state.get("attempts", [])
                if year + "060100" <= a.get("cycle", "") <= year + "093012"]
    singles = [elapsed for a in attempts if a["model"] == model and not a.get("pair_cycles")
               and a.get("status") == "successful" and (elapsed := _seconds(a))]
    validated = defaultdict(set)
    bad = set()
    for r in records:
        if not r.get("pair_cycles"):
            continue
        if r.get("pair_invalid") or r.get("result_expired"):
            bad.add(r["job_id"])
        elif r.get("pair_checksum") and r.get("retained_path") and (r["model"], r["cycle"]) in public:
            validated[r["job_id"]].add((r["model"], r["cycle"]))
    pilot_ok = False
    days = 1
    slow_pairs = 0
    seen = set()
    for a in attempts:
        cycles = a.get("pair_cycles")
        if not cycles or a["job_id"] in seen:
            continue
        job = a["job_id"]
        seen.add(job)
        count = len(cycles) // 2
        complete = validated[job] == {(a["model"], c) for c in cycles}
        if (complete and a["model"] == pilot["model"]
                and cycles == [pilot["date"] + h for h in ("00", "12")]):
            pilot_ok = True
        if a["model"] != model:
            continue
        if job in bad or a.get("batch_unusable") or (
            a.get("status") in {"failed", "rejected"} and a.get("failure_kind") != "queue_limit"
        ):
            limit = min(limit, count // 2)
        elif complete:
            elapsed = _seconds(a)
            if elapsed and singles and elapsed / len(cycles) < median(singles[-12:]):
                slow_pairs = 0
                days = max(days, count * 2)
            elif elapsed and singles:
                days = max(1, count // 2)
                if count == 1:
                    slow_pairs += 1
                    if slow_pairs >= 2:
                        return 0
    # Cap a large ECMWF ensemble at four starts (about 1.2 GB of regional GRIB).
    return min(days, limit, 2 if model == "tigge-ecmwf" else MAX_DAYS) if pilot_ok else 0


def companions(item: dict, candidates: list[dict], latest: dict, days: int, year: str) -> list[dict]:
    """Take complete adjacent days only. Preserve the highest-priority start."""
    model, cycle = item["model"], item["cycle"]
    if days < 1 or not year + "060100" <= cycle <= year + "093012":
        return []
    def axis(row):
        return int(row.get("first_step_hours", 0)), int(row["horizon_hours"])

    choices = {row["cycle"]: row for row in candidates if row["model"] == model
               and (model, row["cycle"]) not in latest and axis(item) == axis(row)
               and year + "060100" <= row["cycle"] <= year + "093012"}
    anchor = parse_cycle(cycle).date()
    def both(day):
        return [day.strftime("%Y%m%d") + hour for hour in ("00", "12")]

    starts = both(anchor)
    if cycle not in starts or any(c not in choices for c in starts):
        return []
    # Prefer earlier initialisations for a genesis case, then use later ones.
    for direction in (-1, 1):
        for i in range(1, days):
            other = both(anchor + timedelta(days=direction * i))
            if len(starts) >= 2 * days or any(c not in choices for c in other):
                break
            starts.extend(other)
    return [choices[c] for c in sorted(starts) if c != cycle]
