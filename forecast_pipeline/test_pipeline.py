#!/usr/bin/env python3
"""Fast contract tests for the static forecast data pipeline."""

from __future__ import annotations

import base64
import errno
import gzip
import json
import stat
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pandas as pd

from forecast_pipeline import (
    aigefs_shards,
    merge_archives,
    merge_runs,
    migrate_track_sidecars,
    weathernext2_shards,
)
from forecast_pipeline.plan_archive_weather import weather_backfill_cycles
from forecast_pipeline.forecast_core import (
    GRID_LATS,
    GRID_LONS,
    GridField,
    ManifestLock,
    atomic_write_json,
    candidate_cycles,
    client_recent_entries,
    compact_weather,
    compact_track_payload,
    filter_unphysical_tracks,
    manifest_lock_path,
    manifest_entry_horizon_hours,
    publish_client_manifests,
    trailing_24h,
    track_sidecar_url,
    validate_cycle_payload,
)
from forecast_pipeline.sources import (
    MODEL_DEFINITIONS,
    BadcUkmoAdapter,
    DownloadError,
    EcmwfHresHybridAdapter,
    MogrepsAdapter,
    NcepAdapter,
    NoaaGraphCastAdapter,
    TIGGE_CENTRES,
    TIGGE_MODEL_IDS,
    TiggeAdapter,
    TiggeEcmwfHybridAdapter,
    TiggeEcmwfAdapter,
    TiggeNcepAdapter,
    TiggeWeatherBenchAdapter,
    WeatherBenchHresAdapter,
    WeatherNext2Adapter,
    _interpolate_isolated_native_gaps,
    _fetch_record,
    _validate_local_grib_cycle,
    adapter_for,
    available_forecast_steps,
    parse_ecmwf_index,
    parse_ncep_index,
    tigge_archive_provider,
)
from forecast_pipeline.tigge_catalogue import REQUIRED_FIELDS, TiggeAvailability
from forecast_pipeline.cma_tigge import extract_download
from forecast_pipeline.analysis_history import (
    analysis_centres,
    replace_analysis_entry,
)
from forecast_pipeline.archive import AtlasVerifier, archive_manifest_entry, archive_payload
from forecast_pipeline.archive_verification import normalized_matches
from forecast_pipeline.plan_recent import planned_recent_cycles
from forecast_pipeline.update import replace_recent_entry
from forecast_pipeline.v56_tracking import (
    _hourly_axis,
    _longest_true_run,
    accumulated_to_hourly_precipitation,
    interpolate_hourly,
    merge_persistent_same_member_coalescences,
    rolling_24h,
)
from forecast_pipeline.versions import model_version
from forecast_pipeline.watch_archive_publish import read_target_manifest, target_state, update_progress


class RecordingClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[int, int | None] | None]] = []

    def get(self, url: str, *, byte_range: tuple[int, int | None] | None = None) -> bytes:
        self.calls.append((url, byte_range))
        return b"GRIB"


class StubVerifier:
    def verification(self, payload):
        return {"status": "no_match", "tracks": [], "matches": []}


class ForecastPipelineContractTests(unittest.TestCase):

    def test_progressive_publisher_retries_stale_manifest_handle(self) -> None:
        path = Path("/unused/manifest.json")
        with patch("forecast_pipeline.watch_archive_publish.read_manifest", side_effect=[
            OSError(errno.ESTALE, "Stale file handle"), {"archive": []},
        ]) as reader, patch("forecast_pipeline.watch_archive_publish.time.sleep") as sleeper:
            self.assertEqual(read_target_manifest(path), {"archive": []})
        self.assertEqual(reader.call_count, 2)
        sleeper.assert_called_once()

        with patch("forecast_pipeline.watch_archive_publish.read_manifest", side_effect=OSError(errno.EACCES, "denied")), patch("forecast_pipeline.watch_archive_publish.time.sleep") as sleeper:
            with self.assertRaises(OSError):
                read_target_manifest(path)
        sleeper.assert_not_called()

    def test_archive_verification_is_one_to_one_within_each_member(self) -> None:
        verifier = AtlasVerifier.__new__(AtlasVerifier)
        candidates = {
            "a": [(10.0, {"forecast_track_id": "a", "era5_track_id": 1, "member": "p01"}),
                  (20.0, {"forecast_track_id": "a", "era5_track_id": 2, "member": "p01"})],
            "b": [(11.0, {"forecast_track_id": "b", "era5_track_id": 1, "member": "p01"}),
                  (12.0, {"forecast_track_id": "b", "era5_track_id": 2, "member": "p01"})],
            "c": [(9.0, {"forecast_track_id": "c", "era5_track_id": 1, "member": "p02"})],
        }
        verifier._candidate_matches = lambda payload, track: candidates[track["id"]]
        matches = verifier._one_to_one_matches({
            "tracks": [
                {"id": "a", "member": "p01"}, {"id": "b", "member": "p01"},
                {"id": "c", "member": "p02"},
            ]
        })
        self.assertEqual(
            {(item["forecast_track_id"], item["era5_track_id"]) for item in matches},
            {("a", 1), ("b", 2), ("c", 1)},
        )

    def test_legacy_archive_matches_are_deduplicated_per_member(self) -> None:
        payload = {
            "tracks": [
                {"id": "p01-a", "member": "p01"}, {"id": "p01-b", "member": "p01"},
                {"id": "p02-a", "member": "p02"},
            ],
            "verification": {"matches": [
                {"forecast_track_id": "p01-a", "era5_track_id": 8, "median_distance_km": 20, "p90_distance_km": 30, "overlap_hours": 24},
                {"forecast_track_id": "p01-b", "era5_track_id": 8, "median_distance_km": 80, "p90_distance_km": 90, "overlap_hours": 24},
                {"forecast_track_id": "p02-a", "era5_track_id": 8, "median_distance_km": 25, "p90_distance_km": 35, "overlap_hours": 24},
            ]},
        }
        matches = normalized_matches(payload)
        self.assertEqual([item["forecast_track_id"] for item in matches], ["p01-a", "p02-a"])

    def test_weathernext2_decodes_native_zarr_member_onto_atlas_grid(self) -> None:
        import xarray as xr

        cycle = datetime(2026, 9, 8, 0, tzinfo=UTC)
        shape_surface = (2, 2, GRID_LATS.size, GRID_LONS.size)
        shape_pressure = (2, 2, 3, GRID_LATS.size, GRID_LONS.size)
        surface = np.ones(shape_surface, dtype=np.float32)
        pressure = np.ones(shape_pressure, dtype=np.float32)
        dataset = xr.Dataset(
            {
                "mean_sea_level_pressure": (("sample", "time", "lat", "lon"), surface * 100_000),
                "10m_u_component_of_wind": (("sample", "time", "lat", "lon"), surface * 3),
                "10m_v_component_of_wind": (("sample", "time", "lat", "lon"), surface * 4),
                "total_precipitation_6hr": (
                    ("sample", "time", "lat", "lon"),
                    surface * 0.006,
                    {"units": "m"},
                ),
                "u_component_of_wind": (("sample", "time", "level", "lat", "lon"), pressure * 2),
                "v_component_of_wind": (("sample", "time", "level", "lat", "lon"), pressure * 1),
            },
            coords={
                "sample": [0, 1],
                "time": np.asarray([6, 12], dtype="timedelta64[h]"),
                "level": [850, 700, 500],
                "lat": GRID_LATS,
                "lon": GRID_LONS,
            },
        )
        tracked = SimpleNamespace(
            tracks=[{
                "id": "m01-T01", "member": "m01",
                "points": [[6, 80.0, 20.0, 4.0], [12, 81.0, 21.0, 5.0]],
            }],
            detector_candidates=2, linker_summary={}, qa_crosscheck={}
        )
        adapter = WeatherNext2Adapter(dataset_opener=lambda unused: dataset)
        with patch("forecast_pipeline.sources.track_forecast_member", return_value=tracked) as track:
            result = adapter.load_member(cycle, [6, 12], "m01")
        arguments = track.call_args.kwargs
        np.testing.assert_allclose(arguments["mslp_hpa"], 1000.0)
        np.testing.assert_allclose(arguments["wind_10m"][0], 3.0)
        np.testing.assert_allclose(arguments["wind_10m"][1], 4.0)
        np.testing.assert_allclose(arguments["precipitation_cumulative_mm"][0], 6.0)
        np.testing.assert_allclose(arguments["precipitation_cumulative_mm"][1], 12.0)
        self.assertEqual(arguments["steps"], [6, 12])
        self.assertEqual(result["member"], "m01")
        self.assertEqual(result["vorticity"].shape, (2, GRID_LATS.size, GRID_LONS.size))
        self.assertEqual(
            result["tracks"][0]["centre_precipitation_24h"],
            [[6, 6.0], [12, 12.0]],
        )

        # The current model documentation also exposes pressure variables with
        # the level encoded in each variable name. Keep both GCS schemas valid.
        flat = dataset.drop_vars(["u_component_of_wind", "v_component_of_wind"])
        flat = flat.rename({"total_precipitation_6hr": "total_precipitation"})
        for level_index, level in enumerate((850, 700, 500)):
            flat[f"{level}_u_component_of_wind"] = (
                ("sample", "time", "lat", "lon"), pressure[:, :, level_index] * 2
            )
            flat[f"{level}_v_component_of_wind"] = (
                ("sample", "time", "lat", "lon"), pressure[:, :, level_index]
            )
        with patch("forecast_pipeline.sources.track_forecast_member", return_value=tracked) as track:
            adapter.load_member(cycle, [6, 12], "m00", dataset=flat)
        self.assertEqual(track.call_args.kwargs["wind_by_level"][850][0].shape, (2, GRID_LATS.size, GRID_LONS.size))

    def test_weathernext2_registration_schedule_and_terms(self) -> None:
        cycle = datetime(2026, 9, 8, 0, tzinfo=UTC)

        class Filesystem:
            def exists(self, path):
                return path.endswith("20260908_00hr_01_preds/success")

        adapter = WeatherNext2Adapter(filesystem=Filesystem())
        self.assertTrue(adapter.cycle_complete(cycle, 360))
        self.assertFalse(adapter.cycle_complete(cycle, 366))
        self.assertEqual(available_forecast_steps("weathernext2", cycle), list(range(6, 361, 6)))
        self.assertEqual(adapter_for("weathernext2").definition.expected_members, 64)
        definition = MODEL_DEFINITIONS["weathernext2"]
        self.assertEqual(definition.kind, "ensemble")
        self.assertIn("Experimental Data Terms", definition.licence)
        self.assertEqual(
            model_version("weathernext2", cycle)["label"],
            "WeatherNext 2 operational v2.0.0",
        )

    def test_weathernext2_member_parallel_combination_requires_45_members(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for number in range(46):
                member = f"m{number:02d}"
                track = {"id": member, "points": []}
                if number == 45:
                    track["points"] = [[6, 80.0, 20.0], [7, 92.0, 30.0]]
                np.savez_compressed(
                    root / f"{member}.npz",
                    cycle=np.asarray("2026090800"),
                    member=np.asarray(member),
                    steps=np.asarray([6, 12], dtype=np.int16),
                    vorticity=np.full((2, 2, 2), number, dtype=np.float32),
                    precipitation=np.full((2, 2, 2), number * 2, dtype=np.float32),
                    tracks=np.frombuffer(json.dumps([track]).encode(), dtype=np.uint8),
                    tracking_qa=np.frombuffer(json.dumps({"member": member}).encode(), dtype=np.uint8),
                )
            with patch.object(
                WeatherNext2Adapter,
                "payload_from_results",
                return_value={"source": {"retrieval": "GCS"}},
            ) as build:
                payload = weathernext2_shards.combined_payload(
                    "2026090800", sorted(root.glob("m*.npz"))
                )
            results = build.call_args.args[2]
            self.assertEqual(len(results), 45)
            self.assertEqual(results[0]["member"], "m00")
            self.assertEqual(results[-1]["member"], "m44")
            self.assertIn("m45", build.call_args.args[3][1])
            self.assertEqual(payload["source"]["retrieval"], "GCS")

        newest = datetime(2026, 9, 8, 0, tzinfo=UTC)
        missing = weathernext2_shards.missing_recent_cycles(
            {
                "recent": {
                    "weathernext2": [
                        {
                            "cycle": "2026090718",
                            "cycle_utc": "2026-09-07T18:00:00Z",
                            "valid_end_utc": "2026-09-22T18:00:00Z",
                        }
                    ]
                }
            },
            newest,
        )
        self.assertNotIn("2026090718", missing)
        self.assertEqual(missing[0], "2026090800")
        self.assertEqual(len(missing), 12)

    def test_parallel_aigefs_members_combine_with_ensemble_mean(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for number in range(1, 16):
                track = {"id": f"p{number:02d}"}
                if number == 15:
                    track["points"] = [[0, 80.0, 20.0], [1, 92.0, 30.0]]
                tracks = json.dumps([track]).encode("utf-8")
                qa = json.dumps({"member": f"p{number:02d}"}).encode("utf-8")
                np.savez_compressed(
                    root / f"p{number:02d}.npz",
                    cycle=np.asarray("2026090100"),
                    member=np.asarray(f"p{number:02d}"),
                    steps=np.asarray([0, 6], dtype=np.int16),
                    vorticity=np.full((2, 2, 2), number, dtype=np.float32),
                    precipitation=np.full((2, 2, 2), number * 2, dtype=np.float32),
                    tracks=np.frombuffer(tracks, dtype=np.uint8),
                    tracking_qa=np.frombuffer(qa, dtype=np.uint8),
                    source_gap_steps=np.asarray([], dtype=np.int16),
                )
            with patch.object(
                NcepAdapter, "_payload", return_value={"source": {}, "members": {}}
            ) as build:
                payload = aigefs_shards.combined_payload(
                    "2026090100", sorted(root.glob("p*.npz"))
                )
            arguments = build.call_args.args
            self.assertEqual(arguments[1], [0, 6])
            self.assertEqual(arguments[3], [f"p{number:02d}" for number in range(1, 15)])
            np.testing.assert_allclose(arguments[4], 7.5)
            np.testing.assert_allclose(arguments[5], 15.0)
            self.assertIn("p15", arguments[6][1])
            self.assertEqual(build.call_args.kwargs["expected_members"], 31)
            self.assertIn("member-parallel", payload["source"]["retrieval"])
            self.assertEqual(payload["members"]["minimum_published"], 11)
            with self.assertRaisesRegex(RuntimeError, "11 are required"):
                aigefs_shards.combined_payload(
                    "2026090100", sorted(root.glob("p0[1-9].npz"))
                )

        newest = datetime(2026, 9, 3, 0, tzinfo=UTC)
        missing = aigefs_shards.missing_recent_cycles({
            "recent": {"aigefs": [{
                "cycle": "2026090218", "cycle_utc": "2026-09-02T18:00:00Z",
                "valid_end_utc": "2026-09-18T18:00:00Z",
            }]},
            "archive": [{
                "model": "aigefs", "cycle": "2026090206",
                "cycle_utc": "2026-09-02T06:00:00Z",
                "valid_end_utc": "2026-09-18T06:00:00Z",
            }],
        }, newest)
        self.assertEqual(missing[0], "2026090300")
        self.assertNotIn("2026090218", missing)
        self.assertNotIn("2026090206", missing)
        self.assertEqual(len(missing), 11)

        partial = aigefs_shards.missing_recent_cycles({
            "recent": {"aigefs": [{
                "cycle": "2026090218", "cycle_utc": "2026-09-02T18:00:00Z",
                "valid_end_utc": "2026-09-18T18:00:00Z",
                "members_available": 14, "members_expected": 31,
            }]},
        }, newest)
        self.assertIn("2026090218", partial)

    def test_badc_cycle_audit_rejects_mislabelled_grib_header(self) -> None:
        cycle = datetime(2026, 7, 7, 12, tzinfo=UTC)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "mislabelled.grib"
            path.write_bytes(b"GRIB")
            handle = object()
            with (
                patch("forecast_pipeline.sources.codes_grib_new_from_file", return_value=handle),
                patch("forecast_pipeline.sources.codes_get", side_effect=[20260708, 0]),
                patch("forecast_pipeline.sources.codes_release") as release,
                self.assertRaisesRegex(DownloadError, "disagrees with requested 202607071200"),
            ):
                _validate_local_grib_cycle(path, cycle)
            release.assert_called_once_with(handle)

    def test_badc_cycle_complete_checks_every_selected_file_header(self) -> None:
        adapter = BadcUkmoAdapter(root="/unused")
        cycle = datetime(2026, 7, 7, 12, tzinfo=UTC)
        with (
            patch.object(adapter, "_field_path", return_value=Path("/unused/file.grib")),
            patch(
                "forecast_pipeline.sources._validate_local_grib_cycle",
                side_effect=DownloadError("wrong cycle"),
            ) as validate,
        ):
            self.assertFalse(adapter.cycle_complete(cycle, 144))
        validate.assert_called_once_with(Path("/unused/file.grib"), cycle)

    def test_badc_cycle_complete_rejects_missing_lead_despite_filename(self) -> None:
        adapter = BadcUkmoAdapter(root="/unused")
        cycle = datetime(2026, 9, 16, 0, tzinfo=UTC)
        records = [SimpleNamespace(end_step=step) for step in range(0, 139, 6)]
        with (
            patch.object(adapter, "_field_path", return_value=Path("/unused/file_000144.grib")),
            patch("forecast_pipeline.sources._validate_local_grib_cycle"),
            patch("forecast_pipeline.sources._read_local_grib", return_value=records),
        ):
            self.assertFalse(adapter.cycle_complete(cycle, 144))

    def test_recent_cleanup_never_removes_long_term_archive_assets(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cycle_dir = root / "cycles/gfs"
            archive_dir = root / "archive/gfs"
            cycle_dir.mkdir(parents=True)
            archive_dir.mkdir(parents=True)
            old_cycle = cycle_dir / "2026082800.json.gz"
            new_cycle = cycle_dir / "2026083000.json.gz"
            archived = archive_dir / "2026082800.json.gz"
            for path in (old_cycle, new_cycle, archived):
                path.write_bytes(b"payload")
            manifest = {
                "latest": {"gfs": {"url": "cycles/gfs/2026083000.json.gz"}},
                "recent": {"gfs": [{"url": "cycles/gfs/2026083000.json.gz"}]},
            }
            merge_runs.clean_superseded_weather(root, manifest)
            self.assertFalse(old_cycle.exists())
            self.assertTrue(new_cycle.exists())
            self.assertTrue(archived.exists())

    def test_merge_accepts_a_single_model_cycle_staging_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            direct = root / "manifest.json"
            direct.write_text("{}")
            nested = root / "another/manifest.json"
            nested.parent.mkdir()
            nested.write_text("{}")
            self.assertEqual(merge_runs.staging_manifest_paths(root), [direct])
            direct.unlink()
            self.assertEqual(merge_runs.staging_manifest_paths(root), [nested])

    def test_atomic_directory_manifest_lock_is_exclusive_and_releases(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with ManifestLock(root):
                self.assertTrue(manifest_lock_path(root).is_dir())
                with self.assertRaises(BlockingIOError):
                    ManifestLock(root, blocking=False).acquire()
            self.assertFalse(manifest_lock_path(root).exists())

    def test_isolated_noaa_member_gap_is_interpolated_but_edges_and_runs_fail(self) -> None:
        first = np.asarray([[0.0, 4.0]], dtype=np.float32)
        last = np.asarray([[12.0, 16.0]], dtype=np.float32)
        repaired = _interpolate_isolated_native_gaps([first, None, last], [264, 270, 276])
        np.testing.assert_allclose(repaired[1], [[6.0, 10.0]])
        with self.assertRaisesRegex(RuntimeError, "not bounded"):
            _interpolate_isolated_native_gaps([None, first], [0, 6])
        with self.assertRaisesRegex(RuntimeError, "not isolated"):
            _interpolate_isolated_native_gaps([first, None, None, last], [0, 6, 12, 18])

    def test_nonblocking_archive_publish_retains_staging_when_lock_is_busy(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            target = root / "target"
            source.mkdir()
            atomic_write_json(
                source / "manifest.json",
                {"schema": "mla-forecast-manifest-v1", "tigge_archive": []},
            )
            with ManifestLock(target):
                with patch(
                    "sys.argv",
                    [
                        "merge_archives",
                        "--target",
                        str(target),
                        "--collection",
                        "tigge",
                        "--nonblocking-lock",
                        str(source),
                    ],
                ):
                    merge_archives.main()
            self.assertFalse((target / "manifest.json").exists())

    def test_same_horizon_weather_payload_replaces_track_only_archive(self) -> None:
        existing = {
            "cycle_utc": "2021-07-01T00:00:00Z",
            "valid_end_utc": "2021-07-17T00:00:00Z",
            "weather_fields": [],
        }
        enriched = {
            **existing,
            "weather_fields": ["precipitation", "vorticity"],
        }
        self.assertTrue(merge_archives.archive_entry_improves(existing, enriched, True))
        self.assertFalse(merge_archives.archive_entry_improves(enriched, existing, True))
        more_members = {**existing, "members_available": 64}
        fewer_members = {**existing, "members_available": 45}
        self.assertTrue(merge_archives.archive_entry_improves(fewer_members, more_members, True))
        self.assertFalse(merge_archives.archive_entry_improves(more_members, fewer_members, True))
        self.assertFalse(merge_archives.archive_entry_improves(
            {**more_members, "weather_fields": ["precipitation"]},
            {**more_members, "members_available": 65, "weather_fields": []}, True))

    def test_archive_weather_plan_selects_only_missing_supported_fields(self) -> None:
        manifest = {
            "archive": [
                {
                    "model": "gfs", "cycle": "2021070100",
                    "cycle_utc": "2021-07-01T00:00:00Z",
                    "valid_start_utc": "2021-07-01T00:00:00Z",
                    "valid_end_utc": "2021-07-17T00:00:00Z",
                    "weather_fields": [],
                },
                {
                    "model": "ifs", "cycle": "2021070100",
                    "cycle_utc": "2021-07-01T00:00:00Z",
                    "valid_start_utc": "2021-07-01T00:00:00Z",
                    "valid_end_utc": "2021-07-11T00:00:00Z",
                    "weather_fields": ["precipitation", "vorticity"],
                },
            ],
        }
        planned = weather_backfill_cycles(manifest, {"gfs", "ifs"})
        self.assertEqual([(item["model"], item["cycle"]) for item in planned], [("gfs", "2021070100")])
        self.assertEqual(planned[0]["horizon_hours"], 384)

    def test_candidate_cycles_are_six_hourly_and_descending(self) -> None:
        now = datetime(2026, 8, 30, 13, 47, tzinfo=UTC)
        values = candidate_cycles(now, limit=3)
        self.assertEqual([item.strftime("%Y%m%d%H") for item in values], ["2026083012", "2026083006", "2026083000"])

    def test_ncep_last_inventory_record_uses_open_ended_range(self) -> None:
        records = parse_ncep_index("1:0:d=20260830:PRMSL:mean sea level:\n2:120:d=20260830:VGRD:10 m above ground:\n")
        self.assertEqual(records[0].length, 120)
        self.assertEqual(records[1].length, -1)
        client = RecordingClient()
        self.assertEqual(_fetch_record(client, "https://example.test/file.grb2", records[1]), b"GRIB")
        self.assertEqual(client.calls, [("https://example.test/file.grb2", (120, None))])

    def test_ecmwf_json_index_preserves_member_metadata(self) -> None:
        line = '{"_offset":10,"_length":24,"param":"u","levelist":"850","number":"7"}'
        record = parse_ecmwf_index(line)[0]
        self.assertEqual((record.offset, record.length), (10, 24))
        self.assertEqual(record.attributes["number"], "7")

    def test_noaa_models_disclose_the_operational_cloud_feeds(self) -> None:
        for model in ("gfs", "gefs"):
            definition = MODEL_DEFINITIONS[model]
            self.assertEqual(definition.source_name, "NOAA Open Data cloud mirror")
            self.assertIn("registry.opendata.aws", definition.source_url)

    def test_available_step_schedules_retain_each_provider_horizon(self) -> None:
        cycle_00 = datetime(2026, 8, 30, 0, tzinfo=UTC)
        cycle_06 = datetime(2026, 8, 30, 6, tzinfo=UTC)
        self.assertEqual(available_forecast_steps("gfs", cycle_00)[-1], 384)
        self.assertEqual(available_forecast_steps("gefs", cycle_00)[-1], 384)
        self.assertEqual(available_forecast_steps("aigfs", cycle_00)[-1], 384)
        self.assertEqual(available_forecast_steps("aigefs", cycle_00)[-1], 384)
        self.assertEqual(available_forecast_steps("graphcast-noaa", cycle_00)[-1], 240)
        self.assertEqual(available_forecast_steps("graphcast-ifs-noaa", cycle_00)[-1], 240)
        self.assertEqual(available_forecast_steps("ifs", cycle_00)[-1], 360)
        self.assertEqual(available_forecast_steps("ifs", cycle_06)[-1], 144)
        self.assertEqual(available_forecast_steps("aifs-ens", cycle_06)[-1], 360)
        self.assertEqual(available_forecast_steps("weathernext2", cycle_06)[0], 6)
        self.assertEqual(available_forecast_steps("weathernext2", cycle_06)[-1], 360)
        self.assertEqual(available_forecast_steps("tigge-ecmwf", cycle_00)[-1], 360)
        self.assertEqual(available_forecast_steps("tigge-jma", cycle_00)[-1], 264)
        self.assertEqual(available_forecast_steps("tigge-eccc", cycle_00)[-1], 384)
        self.assertEqual(available_forecast_steps("ukmo-global", cycle_00)[-1], 144)
        self.assertEqual(available_forecast_steps("mogreps-g", cycle_00)[-1], 246)
        self.assertTrue(all(step % 6 == 0 for step in available_forecast_steps("gfs", cycle_00)))

    def test_mogreps_paths_preserve_native_accumulation_intervals(self) -> None:
        cycle = datetime(2026, 8, 30, 0, tzinfo=UTC)
        self.assertEqual(
            MogrepsAdapter._instant_key(cycle, 6, "pressure_at_mean_sea_level"),
            "global-ensemble/2026/08/30/T0000Z/20260830T0600Z-PT0006H00M-pressure_at_mean_sea_level.nc",
        )
        self.assertTrue(MogrepsAdapter._precip_key(cycle, 132).endswith("-PT01H.nc"))
        self.assertTrue(MogrepsAdapter._precip_key(cycle, 135).endswith("-PT03H.nc"))
        leads = MogrepsAdapter._precip_interval_leads(138)
        self.assertEqual(leads[:3], [1, 2, 3])
        self.assertEqual(leads[-3:], [132, 135, 138])
        self.assertEqual(len(leads), 134)

    def test_mogreps_metadata_and_adapter_are_registered(self) -> None:
        definition = MODEL_DEFINITIONS["mogreps-g"]
        self.assertEqual(definition.expected_members, 18)
        self.assertEqual(definition.source_name, "Met Office AWS Open Data")
        adapter = MogrepsAdapter(s3_client=SimpleNamespace())
        self.assertEqual(adapter.definition.id, "mogreps-g")
        version = model_version("mogreps-g", datetime(2026, 8, 30, 0, tzinfo=UTC))
        self.assertEqual(version["label"], "MOGREPS-G operational ensemble")

    def test_cma_cache_requires_both_components_and_exposes_grib(self) -> None:
        cycle = datetime(2021, 9, 9, 0, tzinfo=UTC)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            pressure = root / "tigge-ukmo/2021090900/pressure"
            surface = root / "tigge-ukmo/2021090900/surface"
            pressure.mkdir(parents=True)
            surface.mkdir(parents=True)
            (pressure / "pressure.grib").write_bytes(b"GRIB")
            adapter = TiggeAdapter("tigge-ukmo")
            with patch.dict("os.environ", {"LPS_CMA_TIGGE_CACHE": str(root)}):
                self.assertEqual(adapter._cma_cache_paths(cycle), [])
                raw = surface / "cma-file"
                raw.write_bytes(b"GRIBpayload")
                extracted = extract_download(raw)
                self.assertEqual(extracted[0].suffix, ".grib")
                paths = adapter._cma_cache_paths(cycle)
            self.assertEqual(len(paths), 2)
            self.assertTrue(all(path.suffix == ".grib" for path in paths))

    def test_tigge_queue_limit_errors_are_retryable_but_mars_errors_are_not(self) -> None:
        self.assertTrue(
            TiggeEcmwfAdapter._is_queue_limit_error(
                RuntimeError(
                    "The number of queued requests per user for ECDS datasets is limited"
                )
            )
        )
        self.assertTrue(
            TiggeEcmwfAdapter._is_queue_limit_error(
                RuntimeError("ERROR 101 USER_QUEUED_LIMIT_EXCEEDED")
            )
        )
        self.assertFalse(
            TiggeEcmwfAdapter._is_queue_limit_error(
                RuntimeError("mars - ERROR - requested fields are unavailable")
            )
        )

    def test_tigge_retrieval_waits_and_retries_a_full_queue(self) -> None:
        class QueueLimitedClient:
            calls = 0

            def __init__(self, **unused) -> None:
                pass

            def retrieve(self, unused_dataset, unused_request, target) -> None:
                type(self).calls += 1
                if type(self).calls < 3:
                    raise RuntimeError(
                        "The number of queued requests per user is limited"
                    )
                Path(target).write_bytes(b"GRIB")

        adapter = TiggeEcmwfAdapter()
        adapter.queue_retry_attempts = 3
        adapter.queue_retry_base_seconds = 1
        cycle = datetime(2016, 7, 1, 0, tzinfo=UTC)
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "tigge.grib"
            with (
                patch.dict(
                    "sys.modules",
                    {"cdsapi": SimpleNamespace(Client=QueueLimitedClient)},
                ),
                patch.object(adapter, "_credentials", return_value="test-key"),
                patch("forecast_pipeline.sources.random.uniform", return_value=0),
                patch("forecast_pipeline.sources.time.sleep") as sleep,
            ):
                adapter._retrieve(cycle, [0], target, "cf", "pl")
            self.assertEqual(QueueLimitedClient.calls, 3)
            self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2])
            self.assertEqual(target.read_bytes(), b"GRIB")

    def test_tigge_adapter_uses_each_centres_archive_origin(self) -> None:
        requests = []

        class RecordingCdsClient:
            def __init__(self, **unused) -> None:
                pass

            def retrieve(self, unused_dataset, request, target) -> None:
                requests.append(request)
                Path(target).write_bytes(b"GRIB")

        adapter = TiggeAdapter("tigge-jma")
        cycle = datetime(2016, 7, 1, 0, tzinfo=UTC)
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch.dict("sys.modules", {"cdsapi": SimpleNamespace(Client=RecordingCdsClient)}),
                patch.object(adapter, "_credentials", return_value="test-key"),
            ):
                adapter._retrieve(
                    cycle,
                    [0, 6],
                    Path(directory) / "jma.grib",
                    ("cf", "pf"),
                    "pl",
                )
        self.assertEqual(requests[0]["origin"], "rjtd")
        self.assertEqual(requests[0]["step"], "0/6")
        self.assertEqual(requests[0]["type"], ["cf", "pf"])

    def test_tigge_retrieval_combines_pressure_and_surface_level_families(self) -> None:
        requests = []

        class RecordingCdsClient:
            def __init__(self, **unused) -> None:
                pass

            def retrieve(self, unused_dataset, request, target) -> None:
                requests.append(request)
                Path(target).write_bytes(b"GRIB")

        adapter = TiggeAdapter("tigge-ncmrwf")
        cycle = datetime(2025, 10, 27, 12, tzinfo=UTC)
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch.dict("sys.modules", {"cdsapi": SimpleNamespace(Client=RecordingCdsClient)}),
                patch.object(adapter, "_credentials", return_value="test-key"),
            ):
                adapter._retrieve(
                    cycle,
                    [0, 6],
                    Path(directory) / "ncmrwf.grib",
                    ("cf", "pf"),
                    ("pl", "sfc"),
                )
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["levtype"], ["pl", "sfc"])
        self.assertEqual(requests[0]["levelist"], "500/700/850")
        self.assertEqual(requests[0]["param"], "131/132/151/165/166/228")

    def test_tigge_retrieval_can_probe_one_parameter_family(self) -> None:
        requests = []

        class RecordingCdsClient:
            def __init__(self, **unused) -> None:
                pass

            def retrieve(self, unused_dataset, request, target) -> None:
                requests.append(request)
                Path(target).write_bytes(b"GRIB")

        adapter = TiggeAdapter("tigge-imd")
        cycle = datetime(2024, 12, 23, 12, tzinfo=UTC)
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch.dict("sys.modules", {"cdsapi": SimpleNamespace(Client=RecordingCdsClient)}),
                patch.object(adapter, "_credentials", return_value="test-key"),
            ):
                adapter._retrieve(
                    cycle,
                    [0, 6],
                    Path(directory) / "surface.grib",
                    ("cf", "pf"),
                    "sfc",
                    ("151", "165", "166"),
                )
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["levtype"], "sfc")
        self.assertEqual(requests[0]["param"], "151/165/166")
        self.assertNotIn("levelist", requests[0])

    def test_tigge_download_cache_is_cycle_and_model_specific(self) -> None:
        adapter = TiggeAdapter("tigge-imd")
        cycle = datetime(2024, 7, 1, 0, tzinfo=UTC)
        with patch.dict("os.environ", {"LPS_TIGGE_DOWNLOAD_CACHE": "/tmp/tigge-cache"}):
            self.assertEqual(
                adapter._ecds_cache_path(cycle),
                Path("/tmp/tigge-cache/tigge-imd/2024070100/all.grib"),
            )

    def test_tigge_missing_precipitation_does_not_become_a_dry_score_interval(self) -> None:
        adapter = TiggeAdapter("tigge-ncmrwf")
        cycle = datetime(2025, 10, 27, 12, tzinfo=UTC)
        steps = [0, 6, 12, 18, 24]
        shape = (len(GRID_LATS), len(GRID_LONS))
        fields = {}
        for step in steps:
            fields[("c00", step, "msl", 0)] = GridField(
                np.full(shape, 100_000.0, dtype=np.float32), "msl", "Pa", str(step), "0"
            )
            for level in (850, 700, 500):
                for short_name in ("u", "v"):
                    fields[("c00", step, short_name, level)] = GridField(
                        np.zeros(shape, dtype=np.float32), short_name, "m s-1", str(step), "0"
                    )
            for short_name in ("10u", "10v"):
                fields[("c00", step, short_name, 10)] = GridField(
                    np.zeros(shape, dtype=np.float32), short_name, "m s-1", str(step), "0"
                )
            if step != 6:
                fields[("c00", step, "tp", 0)] = GridField(
                    np.full(shape, float(step), dtype=np.float32), "tp", "mm", str(step), "0"
                )

        tracking_result = SimpleNamespace(
            tracks=[], detector_candidates=0, linker_summary={}, qa_crosscheck={}
        )
        with patch(
            "forecast_pipeline.sources.track_forecast_member",
            return_value=tracking_result,
        ) as tracking:
            result = adapter._load_member(cycle, steps, "c00", fields)
        np.testing.assert_array_equal(
            tracking.call_args.kwargs["precipitation_interval_valid"][:, 0, 0],
            [True, False, False, True, True],
        )
        self.assertEqual(result["precipitation_gap_steps"], [6])

    def test_tigge_catalogue_uses_complete_common_field_axis(self) -> None:
        def rows(origin: str, forecast_type: str, horizon: int) -> list[dict[str, object]]:
            output = []
            for variable, level_type, level_value in REQUIRED_FIELDS:
                field_horizon = horizon - 6 if variable == "10_m_v_component_of_wind" else horizon
                row: dict[str, object] = {
                    "origin": [origin], "forecast_type": [forecast_type],
                    "year": ["2016"], "month": ["07"], "day": ["01"], "time": ["00:00"],
                    "variable": [variable], "level_type": [level_type],
                    "leadtime_hour": [str(value) for value in range(0, field_horizon + 1, 6)],
                }
                if level_value is not None:
                    row["level_value"] = [level_value]
                output.append(row)
            return output

        constraints = rows("jma", "control_forecast", 264) + rows("jma", "perturbed_forecast", 264)
        availability = TiggeAvailability(constraints)
        steps = availability.available_steps("tigge-jma", datetime(2016, 7, 1, tzinfo=UTC))
        self.assertEqual(steps, list(range(0, 259, 6)))
        self.assertEqual(availability.available_steps("tigge-cma", datetime(2016, 7, 1, tzinfo=UTC)), [])

        bom = rows("bom", "control_forecast", 240) + rows("bom", "perturbed_forecast", 240)
        for row in bom:
            if row["level_type"] == ["single_level"]:
                row["leadtime_hour"] = row["leadtime_hour"][1:]
        self.assertEqual(
            TiggeAvailability(bom).available_steps("tigge-bom", datetime(2016, 7, 1, tzinfo=UTC)),
            list(range(6, 235, 6)),
        )

    def test_all_tigge_centres_have_public_model_metadata(self) -> None:
        self.assertEqual(set(TIGGE_MODEL_IDS), set(TIGGE_CENTRES))
        for model in TIGGE_MODEL_IDS:
            definition = MODEL_DEFINITIONS[model]
            self.assertIn("TIGGE", definition.label)
            self.assertIn(definition.licence, {"CC BY 4.0", "CC BY-NC 4.0"})

    def test_manifest_entry_horizon_is_derived_from_valid_end(self) -> None:
        entry = {"cycle_utc": "2026-08-30T00:00:00Z", "valid_end_utc": "2026-09-15T00:00:00Z"}
        self.assertEqual(manifest_entry_horizon_hours(entry), 384)

    def test_noaa_legacy_cloud_layouts_and_ensemble_sizes(self) -> None:
        gfs = NcepAdapter("gfs", client=RecordingClient())
        old_gfs, unused = gfs._urls(datetime(2021, 3, 21, 12, tzinfo=UTC), 120)
        new_gfs, unused = gfs._urls(datetime(2021, 3, 22, 12, tzinfo=UTC), 120)
        self.assertNotIn("/atmos/", old_gfs)
        self.assertIn("/atmos/", new_gfs)

        gefs = NcepAdapter("gefs", client=RecordingClient())
        root_layout, unused = gefs._urls(datetime(2017, 1, 1, tzinfo=UTC), 6, "c00")
        folder_layout, unused = gefs._urls(datetime(2019, 1, 1, tzinfo=UTC), 6, "c00")
        current_layout, unused = gefs._urls(datetime(2026, 8, 30, tzinfo=UTC), 6, "c00")
        self.assertTrue(root_layout.endswith("pgrb2af006"))
        self.assertTrue(folder_layout.endswith("pgrb2a/gec00.t00z.pgrb2af06"))
        self.assertTrue(current_layout.endswith("pgrb2a.0p50.f006"))
        self.assertEqual(len(gefs._member_ids(datetime(2019, 1, 1, tzinfo=UTC), None)), 21)
        self.assertEqual(len(gefs._member_ids(datetime(2026, 1, 1, tzinfo=UTC), None)), 31)

        aigfs = NcepAdapter("aigfs", client=RecordingClient())
        aigfs_url, unused = aigfs._urls(
            datetime(2026, 8, 31, 6, tzinfo=UTC), 384, "det", "pres"
        )
        self.assertIn("/aigfs/v1.1/", aigfs_url)
        self.assertTrue(
            aigfs_url.endswith(
                "/aigfs.20260831/06/model/atmos/grib2/aigfs.t06z.pres.f384.grib2"
            )
        )
        old_aigfs_url, unused = aigfs._urls(
            datetime(2026, 7, 26, 18, tzinfo=UTC), 384, "det", "pres"
        )
        self.assertIn("/aigfs/v1.0/", old_aigfs_url)

        self.assertEqual(NcepAdapter("aigfs").client.retries, 12)
        self.assertEqual(NcepAdapter("aigefs").client.retries, 12)
        self.assertEqual(NcepAdapter("gfs").client.retries, 4)

        aigefs = NcepAdapter("aigefs", client=RecordingClient())
        aigefs_url, unused = aigefs._urls(
            datetime(2026, 8, 31, tzinfo=UTC), 6, "p01", "sfc"
        )
        self.assertIn("/aigefs/v1.0/", aigefs_url)
        self.assertIn("/mem001/model/atmos/grib2/", aigefs_url)
        self.assertTrue(aigefs_url.endswith("aigefs.t00z.sfc.f006.grib2"))
        self.assertEqual(len(aigefs._member_ids(datetime(2026, 8, 31, tzinfo=UTC), None)), 31)

    def test_noaa_source_group_order_skips_absent_ai_file_groups(self) -> None:
        combined = {"combined": ("data", [])}
        self.assertEqual(
            NcepAdapter._source_group_order(combined, ("sfc", "combined")),
            ["combined"],
        )
        split = {"pres": ("pressure", []), "sfc": ("surface", [])}
        self.assertEqual(
            NcepAdapter._source_group_order(split, ("sfc", "combined")),
            ["sfc", "pres"],
        )

    def test_aigefs_retries_whole_members_after_transient_nomads_failure(self) -> None:
        adapter = NcepAdapter("aigefs", client=RecordingClient(), workers=3)
        cycle = datetime(2026, 8, 31, tzinfo=UTC)
        calls: dict[str, int] = {}

        def load_member(unused_cycle, unused_steps, member):
            calls[member] = calls.get(member, 0) + 1
            if member == "p02" and calls[member] == 1:
                raise DownloadError("HTTP Error 302: Moved Temporarily")
            return {
                "member": member,
                "tracks": [],
                "vorticity": np.ones((2, 1, 1), dtype=np.float32),
                "precipitation": np.ones((2, 1, 1), dtype=np.float32),
                "source_gap_steps": [],
                "tracking_qa": {},
            }

        with (
            patch.object(adapter, "resolve_cycle", return_value=cycle),
            patch.object(adapter, "_member_ids", return_value=["p01", "p02", "p03"]),
            patch.object(adapter, "_load_member", side_effect=load_member),
            patch.object(adapter, "_payload", return_value={"source": {}, "method": {}}),
        ):
            adapter.build("2026083100", [0, 6])
        self.assertEqual(calls, {"p01": 1, "p02": 2, "p03": 1})

        graphcast = NoaaGraphCastAdapter(client=RecordingClient())
        self.assertTrue(
            graphcast._url(datetime(2026, 8, 31, 12, tzinfo=UTC)).endswith(
                "/GRAP_v100_GFS/2026/0831/GRAP_v100_GFS_2026083112_f000_f240_06.nc"
            )
        )
        graphcast_ifs = NoaaGraphCastAdapter("graphcast-ifs-noaa", client=RecordingClient())
        self.assertTrue(
            graphcast_ifs._url(datetime(2026, 8, 31, 12, tzinfo=UTC)).endswith(
                "/GRAP_v100_IFS/2026/0831/GRAP_v100_IFS_2026083112_f000_f240_06.nc"
            )
        )
        self.assertEqual(adapter_for("graphcast-ifs-noaa").definition.id, "graphcast-ifs-noaa")
        self.assertTrue(graphcast._supported_cycle(datetime(2023, 7, 1, 6, tzinfo=UTC)))
        self.assertFalse(graphcast._supported_cycle(datetime(2024, 7, 1, 6, tzinfo=UTC)))

    def test_tigge_ncep_uses_noaa_from_2017_without_splitting_model_identity(self) -> None:
        adapter = adapter_for("tigge-ncep", workers=3)
        self.assertIsInstance(adapter, TiggeNcepAdapter)
        source_payload = {
            "model": {"id": "gefs"},
            "source": {
                "gap_reconstruction": {
                    "members": {"p01": [270]},
                    "reconstructed_member_frames": 1,
                }
            },
            "model_version": {"label": "GEFS v11.3"},
            "qa": {},
        }
        with (
            patch.object(adapter.noaa, "build", return_value=source_payload) as noaa_build,
            patch.object(adapter.ecds, "build") as ecds_build,
            patch("forecast_pipeline.sources.validate_cycle_payload", return_value={"status": "passed", "errors": []}),
        ):
            payload = adapter.build("2017010200", [0, 6], member_limit=1)
        noaa_build.assert_called_once_with("2017010200", [0, 6], member_limit=1)
        ecds_build.assert_not_called()
        self.assertEqual(payload["model"]["id"], "tigge-ncep")
        self.assertEqual(payload["model_version"]["label"], "GEFS v11.3")
        self.assertEqual(payload["source"]["service"], "NOAA Open Data GEFS archive")
        self.assertEqual(payload["source"]["gap_reconstruction"]["members"], {"p01": [270]})

    def test_tigge_ncep_keeps_pre_2017_cycles_on_ecds(self) -> None:
        adapter = TiggeNcepAdapter(workers=2)
        source_payload = {"model": {"id": "tigge-ncep"}}
        with (
            patch.object(adapter.ecds, "build", return_value=source_payload) as ecds_build,
            patch.object(adapter.noaa, "build") as noaa_build,
        ):
            payload = adapter.build("2016123100", [0, 6], member_limit=1)
        ecds_build.assert_called_once_with("2016123100", [0, 6], member_limit=1)
        noaa_build.assert_not_called()
        self.assertIs(payload, source_payload)

    def test_tigge_ecmwf_uses_weatherbench_only_for_2018_to_2022(self) -> None:
        adapter = adapter_for("tigge-ecmwf", workers=3)
        self.assertIsInstance(adapter, TiggeEcmwfHybridAdapter)
        weatherbench_payload = {"source": "weatherbench"}
        ecds_payload = {"source": "ecds"}
        with (
            patch.object(adapter.weatherbench, "build", return_value=weatherbench_payload) as weatherbench,
            patch.object(adapter.ecds, "build", return_value=ecds_payload) as ecds,
        ):
            self.assertIs(adapter.build("2020070100", [0, 6]), weatherbench_payload)
            self.assertIs(adapter.build("2017123112", [0, 6]), ecds_payload)
            self.assertIs(adapter.build("2023010100", [0, 6]), ecds_payload)
        weatherbench.assert_called_once_with("2020070100", [0, 6], member_limit=None)
        self.assertEqual(ecds.call_count, 2)

    def test_ifs_uses_weatherbench_hres_only_for_2016_to_2022_history(self) -> None:
        adapter = adapter_for("ifs", workers=3)
        self.assertIsInstance(adapter, EcmwfHresHybridAdapter)
        weatherbench_payload = {"source": "weatherbench"}
        live_payload = {"source": "open-data"}
        with (
            patch.object(adapter.weatherbench, "build", return_value=weatherbench_payload) as weatherbench,
            patch.object(adapter.live, "build", return_value=live_payload) as live,
        ):
            self.assertIs(adapter.build("2020070100", [0, 6]), weatherbench_payload)
            self.assertIs(adapter.build("2026083000", [0, 6]), live_payload)
            self.assertIs(adapter.build("latest", [0, 6]), live_payload)
        weatherbench.assert_called_once_with("2020070100", [0, 6], member_limit=None)
        self.assertEqual(live.call_count, 2)

    def test_weatherbench_hres_archive_bounds_are_explicit(self) -> None:
        adapter = WeatherBenchHresAdapter()
        self.assertTrue(adapter.cycle_complete(datetime(2016, 1, 1, tzinfo=UTC), 240))
        self.assertTrue(adapter.cycle_complete(datetime(2022, 12, 31, 12, tzinfo=UTC), 240))
        self.assertFalse(adapter.cycle_complete(datetime(2023, 1, 1, tzinfo=UTC), 240))
        self.assertFalse(adapter.cycle_complete(datetime(2020, 1, 1, tzinfo=UTC), 246))

    def test_tigge_plan_provider_matches_hybrid_retrieval_route(self) -> None:
        self.assertEqual(
            tigge_archive_provider("tigge-ncep", datetime(2017, 1, 1, tzinfo=UTC)),
            "NOAA Open Data GEFS archive",
        )
        self.assertEqual(
            tigge_archive_provider("tigge-ecmwf", datetime(2020, 7, 1, tzinfo=UTC)),
            "WeatherBench 2 public IFS ENS archive",
        )
        self.assertEqual(
            tigge_archive_provider("tigge-ecmwf", datetime(2017, 12, 31, 12, tzinfo=UTC)),
            "ECMWF ECDS TIGGE archive",
        )

    def test_weatherbench_ecmwf_archive_bounds_are_explicit(self) -> None:
        adapter = TiggeWeatherBenchAdapter()
        self.assertTrue(adapter.cycle_complete(datetime(2018, 1, 1, tzinfo=UTC), 360))
        self.assertTrue(adapter.cycle_complete(datetime(2022, 12, 31, 12, tzinfo=UTC), 360))
        self.assertFalse(adapter.cycle_complete(datetime(2017, 12, 31, 12, tzinfo=UTC), 360))
        self.assertFalse(adapter.cycle_complete(datetime(2023, 1, 1, tzinfo=UTC), 360))

    def test_trailing_precipitation_uses_24_hour_difference(self) -> None:
        cumulative = np.asarray([0, 3, 8, 13, 20, 31], dtype=np.float32)[:, None, None]
        result = trailing_24h(cumulative, [0, 6, 12, 18, 24, 30])[:, 0, 0]
        np.testing.assert_allclose(result, [0, 3, 8, 13, 20, 28])

    def test_weather_encoding_is_deterministic_and_non_negative(self) -> None:
        shape = (2, 2, 2)
        weather = compact_weather(
            np.asarray([-2, 0, 1, 4, 8, 16, 32, np.nan], dtype=np.float32).reshape(shape),
            np.asarray([-3, 0, 0.5, 4, 16, 64, 128, np.nan], dtype=np.float32).reshape(shape),
            "test",
        )
        raw = gzip.decompress(base64.b64decode(weather["vorticity"]["data"]))
        values = np.frombuffer(raw, dtype=np.uint8).reshape(shape) * weather["vorticity"]["scale"]
        self.assertEqual(float(values.min()), 0.0)
        self.assertEqual(float(values.max()), 31.875)

    def test_track_sidecar_keeps_tracks_and_advertises_deferred_weather(self) -> None:
        payload = {
            "schema": "mla-forecast-cycle-v1",
            "tracks": [{"id": "a", "points": [[0, 80, 20, 8.0]]}],
            "weather": {
                "basis": "deterministic",
                "vorticity": {"shape": [1, 2, 2], "data": "abc"},
                "precipitation": {"shape": [1, 2, 2], "data": "def"},
            },
            "tracking_qa": [{"internal": True}],
        }
        sidecar = compact_track_payload(payload)
        self.assertEqual(sidecar["tracks"], payload["tracks"])
        self.assertEqual(sidecar["weather_available"], ["precipitation", "vorticity"])
        self.assertEqual(sidecar["payload_variant"], "tracks")
        self.assertNotIn("weather", sidecar)
        self.assertNotIn("tracking_qa", sidecar)
        self.assertEqual(
            track_sidecar_url("cycles/gfs/2026083000.json.gz"),
            "cycles/gfs/2026083000.tracks.json.gz",
        )

    def test_payload_validator_rejects_duplicate_track_steps(self) -> None:
        payload = {
            "steps": [0, 6],
            "members": {"available": 1, "expected": 1},
            "tracks": [{"id": "x", "points": [[0, 80, 20], [0, 81, 21]]}],
            "systems": [],
            "weather": {
                "vorticity": {"shape": [2, len(GRID_LATS), len(GRID_LONS)]},
                "precipitation": {"shape": [2, len(GRID_LATS), len(GRID_LONS)]},
            },
        }
        result = validate_cycle_payload(payload)
        self.assertEqual(result["status"], "failed")
        self.assertTrue(any("unique and increasing" in item for item in result["errors"]))

    def test_payload_validator_rejects_implausible_track_jumps(self) -> None:
        payload = {
            "steps": [0, 6],
            "members": {"available": 1, "expected": 1},
            "tracks": [{"id": "jump", "points": [[0, 80, 20], [1, 92, 30]]}],
            "systems": [],
            "weather": {
                "vorticity": {"shape": [2, len(GRID_LATS), len(GRID_LONS)]},
                "precipitation": {"shape": [2, len(GRID_LATS), len(GRID_LONS)]},
            },
        }
        result = validate_cycle_payload(payload)
        self.assertEqual(result["status"], "failed")
        self.assertTrue(any("implausible" in item for item in result["errors"]))

    def test_published_motion_gate_drops_the_bad_track_not_the_cycle(self) -> None:
        good = {"id": "good", "points": [[0, 80, 20], [1, 80.2, 20.1]]}
        bad = {"id": "p09-T02", "points": [[13, 80, 20], [14, 82.2, 20]]}
        retained, rejected = filter_unphysical_tracks([good, bad])
        self.assertEqual([track["id"] for track in retained], ["good"])
        self.assertEqual(len(rejected), 1)
        self.assertIn("p09-T02", rejected[0])

    def test_physical_support_run_breaks_across_false_or_missing_hours(self) -> None:
        mask = np.asarray([True, True, False, True, True, True, True])
        steps = np.asarray([0, 1, 2, 3, 4, 6, 7])
        self.assertEqual(_longest_true_run(mask, steps), 2)

    def test_sustained_same_member_coalescence_publishes_only_one_path(self) -> None:
        origin = pd.Timestamp("2026-09-02T00:00:00Z")
        rows = []
        for hour in range(41):
            rows.append({
                "track_id": "earlier",
                "time": origin + pd.Timedelta(hours=hour),
                "lon": 70.0,
                "lat": 22.0,
                "position_source": "interpolated" if hour >= 23 else "observed",
                "score_v53": 5.0,
            })
        for hour in range(10, 41):
            rows.append({
                "track_id": "later",
                "time": origin + pd.Timedelta(hours=hour),
                "lon": 80.0 if hour < 23 else 70.1,
                "lat": 22.0,
                "position_source": "observed",
                "score_v53": 6.0,
            })
        merged, audit = merge_persistent_same_member_coalescences(pd.DataFrame(rows))
        later = merged.loc[merged["track_id"].eq("later")]
        surviving_tail = merged.loc[
            merged["track_id"].eq("earlier")
            & pd.to_datetime(merged["time"], utc=True).ge(origin + pd.Timedelta(hours=23))
        ]
        self.assertEqual(len(audit), 1)
        self.assertEqual(audit[0]["qualifying_close_run_hours"], 6)
        self.assertEqual(audit[0]["continuation_source_track_id"], "later")
        self.assertEqual(pd.to_datetime(later["time"], utc=True).max(), origin + pd.Timedelta(hours=22))
        self.assertEqual(len(surviving_tail), 18)
        self.assertTrue(surviving_tail["position_source"].eq("observed").all())
        self.assertTrue(np.allclose(surviving_tail["lon"], 70.1))

    def test_same_member_paths_remain_merged_after_a_sustained_encounter(self) -> None:
        origin = pd.Timestamp("2026-09-02T00:00:00Z")
        rows = []
        for hour in range(31):
            rows.append({
                "track_id": "first",
                "time": origin + pd.Timedelta(hours=hour),
                "lon": 70.0,
                "lat": 22.0,
                "position_source": "observed",
                "score_v53": 6.0,
            })
        for hour in range(5, 31):
            # Six unresolved hours, followed by an apparent lobe split. Once
            # coalesced, publishing the second identity again would duplicate
            # one same-member forecast disturbance.
            rows.append({
                "track_id": "second",
                "time": origin + pd.Timedelta(hours=hour),
                "lon": 70.4 if 10 <= hour <= 15 else 73.0,
                "lat": 22.0,
                "position_source": "observed",
                "score_v53": 5.0,
            })
        merged, audit = merge_persistent_same_member_coalescences(pd.DataFrame(rows))
        self.assertEqual(len(audit), 1)
        self.assertEqual(audit[0]["merge_time_utc"], "2026-09-02T10:00:00Z")
        self.assertEqual(audit[0]["continuation_source_track_id"], "first")
        second_times = pd.to_datetime(merged.loc[merged["track_id"].eq("second"), "time"], utc=True)
        self.assertEqual(second_times.max(), origin + pd.Timedelta(hours=9))
        surviving = merged.loc[
            merged["track_id"].eq("first")
            & pd.to_datetime(merged["time"], utc=True).ge(origin + pd.Timedelta(hours=16))
        ]
        self.assertTrue(np.allclose(surviving["lon"], 70.0))

    def test_forecast_interpolation_can_begin_after_initialization(self) -> None:
        np.testing.assert_array_equal(_hourly_axis([6, 12]), np.arange(6, 13))
        source = np.asarray([6.0, 12.0], dtype=np.float32)[:, None, None]
        np.testing.assert_allclose(interpolate_hourly(source, [6, 12])[:, 0, 0], np.arange(6.0, 13.0))

    def test_missing_native_precipitation_interval_is_not_invented_as_dry(self) -> None:
        steps = [0, 6, 12, 18, 24, 30]
        cumulative = np.asarray([0, 0, 6, 12, 18, 24], dtype=np.float32)[:, None, None]
        interval_valid = np.asarray([True, False, True, True, True, True])[:, None, None]
        increments = accumulated_to_hourly_precipitation(
            cumulative, steps, interval_valid=interval_valid
        )
        totals, counts = rolling_24h(increments)
        self.assertTrue(np.all(np.isnan(increments[1:7])))
        np.testing.assert_allclose(increments[7:, 0, 0], 1.0)
        self.assertTrue(np.isnan(totals[24, 0, 0]))
        self.assertEqual(int(counts[24, 0, 0]), 18)
        self.assertEqual(float(totals[30, 0, 0]), 24.0)
        self.assertEqual(int(counts[30, 0, 0]), 24)

    def test_atomic_manifest_is_publicly_readable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "nested" / "manifest.json"
            atomic_write_json(target, {"schema": "test"})
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
            self.assertTrue(stat.S_IMODE(target.parent.stat().st_mode) & 0o005)

    def test_client_manifests_keep_latest_separate_from_archive(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = {
                "schema": "mla-forecast-manifest-v1",
                "models": [{"id": "gfs"}],
                "latest": {"gfs": {"cycle": "2026083000"}},
                "recent": {"gfs": []},
                "analysis_history": {"gfs": []},
                "archive": [{"model": "gfs", "cycle": "2026082800"}],
                "tigge_archive": [{"model": "tigge-imd", "cycle": "2025082800"}],
            }
            publish_client_manifests(root, manifest)
            with gzip.open(root / "latest-manifest.json.gz", "rt") as stream:
                latest = json.load(stream)
            with gzip.open(root / "archive-manifest.json.gz", "rt") as stream:
                archive = json.load(stream)
            self.assertEqual(latest["latest"], manifest["latest"])
            self.assertNotIn("archive", latest)
            self.assertEqual(archive["archive"], manifest["archive"])
            self.assertEqual(archive["tigge_archive"], manifest["tigge_archive"])
            self.assertNotIn("latest", archive)

    def test_latest_projection_reuses_recent_operational_archive_cycles(self) -> None:
        manifest = {
            "latest": {"gfs": {
                "cycle": "2026083000", "cycle_utc": "2026-08-30T00:00:00Z",
                "valid_end_utc": "2026-09-15T00:00:00Z", "url": "cycles/gfs/2026083000.json.gz",
            }},
            "recent": {"gfs": [{
                "cycle": "2026082912", "cycle_utc": "2026-08-29T12:00:00Z",
                "valid_end_utc": "2026-09-03T12:00:00Z", "url": "cycles/gfs/2026082912.json.gz",
                "weather_fields": ["vorticity", "precipitation"],
            }]},
            "archive": [{
                "model": "gfs", "cycle": "2026082912", "cycle_utc": "2026-08-29T12:00:00Z",
                "valid_end_utc": "2026-09-14T12:00:00Z", "url": "archive/gfs/2026082912.json.gz",
                "weather_fields": ["vorticity", "precipitation"],
            }, {
                "model": "gfs", "cycle": "2026082800", "cycle_utc": "2026-08-28T00:00:00Z",
                "valid_end_utc": "2026-09-13T00:00:00Z", "url": "archive/gfs/2026082800.json.gz",
                "weather_fields": ["vorticity", "precipitation"],
            }, {
                "model": "gfs", "cycle": "2026082600", "cycle_utc": "2026-08-26T00:00:00Z",
                "valid_end_utc": "2026-09-11T00:00:00Z", "url": "archive/gfs/2026082600.json.gz",
            }],
            "tigge_archive": [{
                "model": "tigge-ncep", "cycle": "2026082912",
                "cycle_utc": "2026-08-29T12:00:00Z", "valid_end_utc": "2026-09-03T12:00:00Z",
                "url": "tigge/tigge-ncep/2026082912.json.gz",
            }],
        }
        projected = client_recent_entries(manifest)
        self.assertEqual(
            [item["cycle"] for item in projected["gfs"]],
            ["2026083000", "2026082912", "2026082800"],
        )
        self.assertEqual(projected["gfs"][1]["url"], "archive/gfs/2026082912.json.gz")
        self.assertNotIn("tigge-ncep", projected)

    def test_sidecar_migration_clears_stale_weather_metadata(self) -> None:
        manifest = {
            "latest": {}, "recent": {},
            "archive": [{
                "model": "gfs", "cycle": "2026083000",
                "url": "archive/gfs/2026083000.json.gz",
                "tracks_url": "cycles/gfs/2026083000.tracks.json.gz",
                "weather_fields": ["precipitation", "vorticity"],
            }],
        }
        migrate_track_sidecars.update_entries(manifest, {
            ("gfs", "2026083000", "archive/gfs/2026083000.json.gz"):
                ("archive/gfs/2026083000.json.gz", []),
        })
        entry = manifest["archive"][0]
        self.assertEqual(entry["tracks_url"], entry["url"])
        self.assertEqual(entry["weather_fields"], [])

    def test_progressive_publisher_ignores_a_stale_completed_plan(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            manifest = {
                "schema": "mla-forecast-manifest-v1",
                "tigge_archive": [{
                    "model": "tigge-ecmwf", "cycle": "2016070100",
                    "cycle_utc": "2016-07-01T00:00:00Z", "valid_end_utc": "2016-07-06T00:00:00Z",
                }],
                "tigge_backfill": {
                    "generated_utc": "2026-08-30T18:36:43Z",
                    "planned_cycles": 1,
                    "status": "complete",
                },
            }
            atomic_write_json(target / "manifest.json", manifest)
            available, status = target_state(
                target,
                "tigge_archive",
                "tigge_backfill",
                ("2026-08-30T19:59:22Z", 958),
            )
            self.assertEqual(available, {("tigge-ecmwf", "2016070100"): 120})
            self.assertEqual(status, "")

            plan = {
                "generated_utc": "2026-08-30T19:59:22Z",
                "cycles": [
                    {"model": "tigge-ecmwf", "cycle": "2006100100", "horizon_hours": 360},
                    {"model": "tigge-ecmwf", "cycle": "2006102412", "horizon_hours": 360},
                ],
            }
            update_progress(target, "tigge_archive", "tigge_backfill", plan)
            updated = json.loads((target / "manifest.json").read_text())
            self.assertEqual(updated["tigge_backfill"]["status"], "running")
            self.assertEqual(updated["tigge_backfill"]["planned_cycles"], 2)
            self.assertEqual(updated["tigge_backfill"]["available_cycles"], 0)

            manifest["tigge_backfill"] = {
                "generated_utc": "2026-08-30T19:59:22Z",
                "planned_cycles": 958,
                "status": "incomplete",
            }
            atomic_write_json(target / "manifest.json", manifest)
            unused, status = target_state(
                target,
                "tigge_archive",
                "tigge_backfill",
                ("2026-08-30T19:59:22Z", 958),
            )
            self.assertEqual(status, "incomplete")

    def test_recent_cycle_window_keeps_weather_cycles_for_72_hours(self) -> None:
        def entry(hours_ago: int) -> dict[str, object]:
            cycle = datetime(2026, 8, 30, 12, tzinfo=UTC) - timedelta(hours=hours_ago)
            return {
                "cycle": cycle.strftime("%Y%m%d%H"),
                "cycle_utc": cycle.isoformat().replace("+00:00", "Z"),
                "url": f"cycles/gfs/{cycle:%Y%m%d%H}.json.gz",
            }

        retained = replace_recent_entry([entry(78), entry(72), entry(66), entry(6)], entry(0))
        self.assertEqual([item["cycle"] for item in retained], [entry(0)["cycle"], entry(6)["cycle"], entry(66)["cycle"], entry(72)["cycle"]])

    def test_recent_plan_covers_72_hours_at_each_models_native_cadence(self) -> None:
        manifest = {
            "latest": {
                "gfs": {
                    "cycle": "2026090218",
                    "cycle_utc": "2026-09-02T18:00:00Z",
                },
                "graphcast-noaa": {
                    "cycle": "2026090212",
                    "cycle_utc": "2026-09-02T12:00:00Z",
                },
            },
        }

        planned = planned_recent_cycles(manifest, 72)
        by_model = {
            model: [item["cycle"] for item in planned if item["model"] == model]
            for model in ("gfs", "graphcast-noaa")
        }
        self.assertEqual(len(by_model["gfs"]), 13)
        self.assertEqual(len(by_model["graphcast-noaa"]), 7)
        self.assertEqual(by_model["gfs"][-1], "2026083018")
        self.assertEqual(by_model["graphcast-noaa"][-1], "2026083012")
        self.assertTrue(
            all(cycle[-2:] in {"00", "12"} for cycle in by_model["graphcast-noaa"])
        )

    def test_analysis_centres_average_t0_and_keep_six_hour_signature(self) -> None:
        payload = {
            "systems": [{"id": "S01", "member_count": 2, "track_ids": ["a", "b"]}],
            "tracks": [
                {
                    "id": "a",
                    "maximum_provisional_category": 1,
                    "points": [[0, 80, 20], [6, 79, 21], [12, 78, 22]],
                },
                {
                    "id": "b",
                    "maximum_provisional_category": 2,
                    "points": [[0, 82, 22], [6, 81, 23], [12, 80, 24]],
                },
            ],
        }
        centres = analysis_centres(payload)
        self.assertEqual(len(centres), 1)
        self.assertEqual((centres[0]["longitude"], centres[0]["latitude"]), (81.0, 21.0))
        self.assertEqual(centres[0]["peak_category"], 2)
        self.assertEqual(centres[0]["match_points"], [[0, 81.0, 21.0], [6, 80.0, 22.0], [12, 79.0, 23.0]])

    def test_analysis_history_retains_fourteen_days(self) -> None:
        newest = datetime(2026, 8, 30, 12, tzinfo=UTC)

        def entry(hours_ago: int) -> dict[str, object]:
            cycle = newest - timedelta(hours=hours_ago)
            return {
                "cycle": cycle.strftime("%Y%m%d%H"),
                "cycle_utc": cycle.isoformat().replace("+00:00", "Z"),
                "centres": [],
            }

        retained = replace_analysis_entry([entry(342), entry(336), entry(6)], entry(0))
        self.assertEqual(
            [item["cycle"] for item in retained],
            [entry(0)["cycle"], entry(6)["cycle"], entry(336)["cycle"]],
        )

    def test_archive_preserves_complete_axis_tracks_and_optional_weather(self) -> None:
        payload = {
            "schema": "mla-forecast-cycle-v1",
            "model": {"id": "gfs", "label": "GFS"},
            "cycle": "2026083000",
            "cycle_utc": "2026-08-30T00:00:00Z",
            "valid_times": ["2026-08-30T00:00:00Z", "2026-08-30T06:00:00Z"],
            "tracks": [{"id": "a", "points": [[0, 80, 20], [1, 81, 21]]}],
            "systems": [{"id": "s"}],
            "weather": {"basis": "deterministic", "vorticity": {"shape": [2, 2, 2]}},
            "tracking_qa": [{"internal": True}],
        }
        archived = archive_payload(payload, StubVerifier())
        self.assertNotIn("weather", archived)
        self.assertNotIn("tracking_qa", archived)
        self.assertEqual(archived["valid_times"], payload["valid_times"])
        self.assertEqual(archived["tracks"], payload["tracks"])
        self.assertEqual(archived["archive_coverage"]["valid_time_count"], 2)
        self.assertEqual(archived["archive_coverage"]["published_track_point_count"], 2)
        self.assertTrue(archived["archive_coverage"]["includes_zero_disturbance_cycles"])
        self.assertEqual(archive_manifest_entry(archived, "archive/gfs/x.json.gz")["analysis_centres"], [])

        operational = archive_payload(payload, StubVerifier(), include_weather=True)
        self.assertEqual(operational["weather"], payload["weather"])
        entry = archive_manifest_entry(operational, "archive/gfs/x.json.gz")
        self.assertEqual(entry["weather_fields"], ["vorticity"])
        self.assertNotIn("tracking_qa", operational)

    def test_model_version_crosswalk_uses_cycle_boundaries(self) -> None:
        before = model_version("gfs", datetime(2021, 3, 22, 11, tzinfo=UTC))
        after = model_version("gfs", datetime(2021, 3, 22, 12, tzinfo=UTC))
        current_gefs = model_version("gefs", datetime(2026, 8, 30, 0, tzinfo=UTC))
        self.assertEqual(before["label"], "GFS v15 family")
        self.assertEqual(after["label"], "GFS v16 family")
        self.assertEqual(current_gefs["label"], "GEFS v12.3.20")

    def test_tigge_version_crosswalk_covers_the_full_archive_plan(self) -> None:
        cycle = datetime(2006, 10, 1, 0, tzinfo=UTC)
        end = datetime(2016, 3, 18, 12, tzinfo=UTC)
        while cycle <= end:
            self.assertNotEqual(model_version("tigge-ecmwf", cycle)["label"], "Version not yet crosswalked")
            cycle += timedelta(hours=12)
        self.assertEqual(
            model_version("tigge-ecmwf", datetime(2008, 3, 11, 11, tzinfo=UTC))["label"],
            "IFS Cycle 32r3",
        )
        self.assertEqual(
            model_version("tigge-ecmwf", datetime(2008, 3, 11, 12, tzinfo=UTC))["label"],
            "IFS Cycle 32r3V",
        )
        self.assertEqual(
            model_version("tigge-ecmwf", datetime(2015, 5, 12, 12, tzinfo=UTC))["label"],
            "IFS Cycle 41r1",
        )
        self.assertEqual(
            model_version("tigge-ecmwf", datetime(2018, 6, 5, 12, tzinfo=UTC))["label"],
            "IFS Cycle 45r1",
        )
        self.assertEqual(
            model_version("tigge-ecmwf", datetime(2021, 10, 12, 12, tzinfo=UTC))["label"],
            "IFS Cycle 47r3",
        )


if __name__ == "__main__":
    unittest.main()
