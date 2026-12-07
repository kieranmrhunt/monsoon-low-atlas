"""Isolated Icechunk reader; emits regional arrays, never forecast tracks.

Run with the Python >=3.12 environment in requirements-dynamical.txt. The
operational Python environment consumes the NPZ using allow_pickle=False and
continues to run the unchanged frozen detector and linker.
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import random
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import numpy as np

DATASETS = {
    "aifs": "ecmwf-aifs-single-forecast-virtual",
    "aifs-ens": "ecmwf-aifs-ens-forecast-virtual",
    "ifs-ens": "ecmwf-ifs-ens-forecast-15-day-0-25-degree-virtual",
    "gfs": "noaa-gfs-forecast-virtual",
    "gefs": "noaa-gefs-forecast-16-day-0-5-degree-virtual",
    "gefs-extended": "noaa-gefs-forecast-35-day-0-5-degree-virtual",
}
IFS_ENS_SHORT_DATASET = "ecmwf-ifs-ens-forecast-6-day-0-25-degree-virtual"
LEVELS = (850, 700, 500)
# Required rainfall was added later than the nominal AIFS archive start.
# https://dynamical.org/catalog/ecmwf-aifs-single-forecast-virtual/validation/
TRACKABLE_START = {
    "aifs": "2025022406",
    "aifs-ens": "2025070106",
    "ifs-ens": "2024040100",
    "gfs": "2021050100",
    "gefs": "2020100100",
    "gefs-extended": "2020100100",
}

INTERVAL_RAIN_MODELS = {"gefs", "gefs-extended"}
DETERMINISTIC_MODELS = {"aifs", "gfs"}


def transient_read(call, attempts=6):
    """Retry the same field after provider throttling, never fill missing data."""
    for attempt in range(attempts):
        try:
            return call()
        except Exception as error:
            message = str(error).lower()
            transient = any(token in message for token in (
                "slowdown", "too many requests", "toomanyrequests", "timed out",
                "timeout", "connection reset", "temporarily unavailable",
                "service unavailable", "status code: 503", "status code: 429",
            ))
            if not transient or attempt + 1 == attempts:
                raise
            delay = min(45, 2 ** (attempt + 1)) + random.uniform(0, 1)
            logging.getLogger(__name__).warning("Transient provider read; retry %d/%d in %.1f s", attempt + 2, attempts, delay)
            time.sleep(delay)


def dataset_for(model: str, cycle: str | None = None) -> str:
    if model == "ifs-ens" and cycle and cycle[-2:] in {"06", "18"}:
        return IFS_ENS_SHORT_DATASET
    return DATASETS[model]


def open_groups(model: str, cycle: str | None = None):
    import dynamical_catalog

    # Resolve the current storage/version through STAC, never a pinned bucket.
    dataset = dataset_for(model, cycle)
    return (
        dynamical_catalog.open(dataset, chunks=None),
        dynamical_catalog.open(dataset, group="pressure_level", chunks=None),
    )


def unit_factor(units: str, kind: str) -> float:
    units = units.lower().replace(" ", "").replace("**", "^")
    accepted = {
        "wind": {"ms-1": 1, "ms^-1": 1, "m/s": 1},
        "pressure": {"pa": .01, "hpa": 1, "mbar": 1},
        "rain": {"kgm-2": 1, "kgm^-2": 1, "mm": 1, "m": 1000},
    }
    if units not in accepted[kind]:
        raise ValueError(f"Unsupported {kind} units: {units!r}")
    return accepted[kind][units]


def cumulative_rain(values: np.ndarray, steps: list[int], model: str) -> np.ndarray:
    if steps != list(range(0, steps[-1] + 1, 6)):
        raise ValueError("Rainfall requires a complete six-hourly axis beginning at zero")
    values = np.asarray(values, dtype=np.float32).copy()
    values[0] = 0  # no accumulation exists at initialization
    if not np.isfinite(values).all() or np.min(values) < -.01:
        raise ValueError("Missing or negative precipitation in a required interval")
    values = np.maximum(values, 0)
    if model in INTERVAL_RAIN_MODELS:
        return np.cumsum(values, axis=0, dtype=np.float32)
    # The GFS virtual GRIB occasionally rounds a cumulative value down by one
    # 1/16-mm packing increment at an isolated cell.  Preserve a strict check
    # against material resets, then restore monotonic cumulative rainfall.
    tolerance = .125 if model == "gfs" else .05
    if np.min(np.diff(values, axis=0)) < -tolerance:
        raise ValueError(f"{model} run-total rainfall resets within the requested cycle")
    return np.maximum.accumulate(values, axis=0)


def regional_field(variable, selection: dict, lats: np.ndarray, lons: np.ndarray) -> np.ndarray:
    selected = variable.sel(selection).sel(latitude=lats, longitude=lons, method="nearest")
    for name, expected in (("latitude", lats), ("longitude", lons)):
        if not np.allclose(selected[name].values, expected, atol=1e-5, rtol=0):
            raise ValueError(f"{name} does not align with the atlas grid")
    return transient_read(lambda: np.asarray(selected.transpose("latitude", "longitude").values, dtype=np.float32))


def probe_availability(surface, model: str, cycle: str, horizon: int) -> dict:
    """Coordinates can be preallocated before all GEFS extension files arrive."""
    steps = sorted({6, horizon} | ({390} if model == "gefs-extended" and horizon > 384 else set()))
    members = (
        list(range(31)) if model in INTERVAL_RAIN_MODELS
        else list(range(1, 51)) if model == "ifs-ens"
        else list(range(51)) if model == "aifs-ens"
        else [None]
    )
    stamp = np.datetime64(datetime.strptime(cycle, "%Y%m%d%H"), "ns")
    field = surface["pressure_reduced_to_mean_sea_level"]

    def present(member):
        for step in steps:
            selection = {"init_time": stamp, "lead_time": np.timedelta64(step, "h")}
            if member is not None:
                selection["ensemble_member"] = member
            try:
                value = regional_field(field, selection, np.array([20.]), np.array([80.]))
            except KeyError:
                return False
            if not np.isfinite(value).all():
                return False
        return True

    with ThreadPoolExecutor(max_workers=min(8, len(members))) as pool:
        flags = list(pool.map(present, members))
    minimum = max(3, math.ceil(len(members) * .7)) if len(members) > 1 else 1
    return {"cycle": cycle, "horizon": horizon, "sampled_steps": steps,
            "members_present": sum(flags), "members_expected": len(members),
            "complete": sum(flags) >= minimum}


def read_member(model: str, cycle: str, member: str, steps: list[int],
                lats: np.ndarray, lons: np.ndarray, workers: int = 4,
                groups=None) -> tuple[dict, dict]:
    if model not in DATASETS:
        raise ValueError(model)
    if cycle < TRACKABLE_START[model]:
        raise ValueError(f"{model} lacks the complete frozen-tracker inputs before {TRACKABLE_START[model]}")
    if model in DETERMINISTIC_MODELS and member != "det":
        raise ValueError(f"{model} has only the deterministic member")
    if model not in DETERMINISTIC_MODELS:
        maximum = 30 if model in INTERVAL_RAIN_MODELS else 50
        allow_control = model != "ifs-ens"
        if not ((allow_control and member == "c00") or (
            member.startswith("p") and member[1:].isdigit() and 1 <= int(member[1:]) <= maximum
        )):
            raise ValueError(f"Invalid {model} member {member}")
    if steps != list(range(0, steps[-1] + 1, 6)):
        raise ValueError("Require complete six-hourly lead times beginning at zero")
    surface, pressure = groups if groups is not None else open_groups(model, cycle)
    stamp = np.datetime64(datetime.strptime(cycle, "%Y%m%d%H"), "ns")
    selection = {"init_time": stamp}
    if model not in DETERMINISTIC_MODELS:
        if model == "gefs-extended" and not cycle.endswith("00"):
            raise ValueError("Extended GEFS is initialized at 00 UTC only")
        selection["ensemble_member"] = 0 if member == "c00" else int(member[1:])
    # Exact initialization, pressure levels and leads: never select a nearby run.
    surface = surface.sel(selection)
    pressure = pressure.sel(selection).sel(pressure_level=list(LEVELS))
    rain_name = "total_precipitation_surface" if model in INTERVAL_RAIN_MODELS else "total_precipitation_run_total_surface"
    specs = {
        "mslp": (surface["pressure_reduced_to_mean_sea_level"], "pressure"),
        "u10": (surface["wind_u_10m"], "wind"),
        "v10": (surface["wind_v_10m"], "wind"),
        "rain": (surface[rain_name], "rain"),
    }
    for level in LEVELS:
        for component in ("u", "v"):
            specs[f"{component}{level}"] = (
                pressure[f"wind_{component}"].sel(pressure_level=level), "wind"
            )
    factors = {key: unit_factor(field.attrs.get("units", ""), kind)
               for key, (field, kind) in specs.items()}

    def read_step(step):
        frame = {}
        for key, (field, kind) in specs.items():
            if key == "rain" and step == 0:
                values = np.zeros((len(lats), len(lons)), dtype=np.float32)
            else:
                values = regional_field(field, {"lead_time": np.timedelta64(step, "h")}, lats, lons) * factors[key]
            finite = np.isfinite(values)
            # Match the ordinary GRIB decoder's complete-grid contract. Do not
            # invent winds if a different source generation masks terrain.
            if not finite.all():
                raise ValueError(f"{model} {cycle} {member} +{step}: {key} has {finite.mean():.1%} finite cells")
            if kind == "wind" and np.nanmax(np.abs(values)) > 200:
                raise ValueError(f"Implausible {key} wind")
            if kind == "pressure" and not (800 < np.nanmin(values) <= np.nanmax(values) < 1100):
                raise ValueError("Implausible mean-sea-level pressure")
            frame[key] = values
        return frame

    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(steps)))) as pool:
        frames = list(pool.map(read_step, steps))
    arrays = {key: np.stack([frame[key] for frame in frames]) for key in specs}
    arrays["rain"] = cumulative_rain(arrays["rain"], steps, model)
    metadata = {
        "schema": "mla-dynamical-member-v1", "dataset": dataset_for(model, cycle),
        "model": model, "cycle": cycle, "member": member, "steps": steps,
        "rainfall": "six-hour interval totals accumulated" if model in INTERVAL_RAIN_MODELS else "run-total accumulation",
        "units": {"mslp": "hPa", "rain": "mm", "wind": "m s-1"},
        "finite_fraction": {key: float(np.isfinite(value).mean()) for key, value in arrays.items()},
    }
    return arrays, metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=tuple(DATASETS), required=True)
    parser.add_argument("--cycle")
    parser.add_argument("--member", default="det")
    parser.add_argument("--horizon", type=int, default=360)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--inventory", action="store_true")
    parser.add_argument("--availability", action="store_true")
    args = parser.parse_args()
    groups = open_groups(args.model, args.cycle)
    if args.availability:
        if not args.cycle:
            parser.error("availability requires --cycle")
        print(json.dumps(probe_availability(groups[0], args.model, args.cycle, args.horizon)))
        return
    if args.inventory:
        surface, pressure = groups
        cycles = [str(value) for value in surface.init_time.values]
        if args.model == "ifs-ens":
            short_surface, _ = open_groups("ifs-ens", "2000010106")
            cycles = sorted(set(cycles) | {str(value) for value in short_surface.init_time.values})
        print(json.dumps({
            "dataset": DATASETS[args.model],
            "cycles": cycles,
            "steps": (surface.lead_time.values / np.timedelta64(1, "h")).astype(int).tolist(),
            "members": surface.ensemble_member.values.tolist() if "ensemble_member" in surface.coords else ["det"],
            "pressure_levels": pressure.pressure_level.values.tolist(),
        }))
        return
    if not args.cycle or not args.output or args.horizon < 6 or args.horizon % 6:
        parser.error("reading requires cycle, output and a positive six-hourly horizon")
    steps = list(range(0, args.horizon + 1, 6))
    lats, lons = np.arange(-15, 46, dtype=np.float32), np.arange(45, 121, dtype=np.float32)
    arrays, metadata = read_member(args.model, args.cycle, args.member, steps, lats, lons, args.workers, groups)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_suffix(f".part-{os.getpid()}")
    with temporary.open("wb") as stream:
        np.savez_compressed(stream, **arrays, latitude=lats, longitude=lons,
                            metadata=np.asarray(json.dumps(metadata, allow_nan=False)))
    os.replace(temporary, args.output)
    print(json.dumps(metadata, allow_nan=False))


if __name__ == "__main__":
    main()
