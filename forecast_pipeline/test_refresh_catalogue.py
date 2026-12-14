"""Exercise ERA5 catalogue changes against isolated, synthetic forecast archives."""

from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from forecast_pipeline import merge_archives, refresh_catalogue as refresh
from forecast_pipeline.archive import AtlasVerifier, archive_manifest_entry
from forecast_pipeline.forecast_core import (
    ARCHIVE_CLIENT_MANIFEST,
    LATEST_CLIENT_MANIFEST,
    atomic_write_json,
    atomic_write_json_gz,
    compact_track_payload,
    iso_z,
    publish_client_manifests,
)


START = datetime(2026, 6, 1, tzinfo=UTC)
END = START + timedelta(hours=6)
FULL = "archive/aigefs/2026060100.json.gz"
TRACKS = "archive/aigefs/2026060100.tracks.json.gz"
PENDING = "pending_catalogue_extension"


class CatalogueRefreshTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, LPS_FORECAST_RUNTIME_ROOT=""))
        self.root = self.temp / "public"
        self.staging = self.temp / "staging"
        assets = self.temp / "assets"
        atomic_write_json(assets / "atlas-build-manifest.json", {"core": "core.json.gz"})
        core = assets / "core.json.gz"
        atomic_write_json_gz(core, {
            "meta": {"coverage_start": iso_z(START), "coverage_end": iso_z(END),
                     "catalogue_version": "test"},
            "track_fields": ["id", "start_ms", "end_ms", "category"],
            "tracks": [[7, int(START.timestamp() * 1000), int(END.timestamp() * 1000), 1]],
            "paths": ["??" * 7],  # Seven hourly positions at zero latitude and longitude.
        })
        self.verifier = AtlasVerifier(core)
        self.enterContext(patch.multiple(
            refresh, create=True, _root=self.root, _staging=self.staging,
            _since=START, _verifier=self.verifier,
        ))
        self.payload = {
            "schema": "mla-forecast-archive-cycle-v1",
            "model": {"id": "aigefs", "label": "AIGEFS"},
            "cycle": "2026060100", "cycle_utc": iso_z(START), "horizon_hours": 6,
            "valid_times": [iso_z(START + timedelta(hours=h)) for h in range(7)],
            "archive_coverage": {"complete_valid_time_axis": True},
            "members": {"available": 30, "expected": 31},
            "tracks": [{"id": "a", "points": [[h, 0, 0] for h in range(7)]}],
            "weather": {"rain": {"shape": [1], "data": [2]}},
            "verification": {"status": PENDING, "coverage_end": iso_z(START)},
        }
        self.entry = archive_manifest_entry(self.payload, FULL, TRACKS)

    def seed(self, root, end=START, *, include_cycle=True):
        if include_cycle:
            atomic_write_json_gz(root / FULL, self.payload)
            atomic_write_json_gz(root / TRACKS, compact_track_payload(self.payload))
        manifest = {
            "schema": "mla-forecast-manifest-v1",
            "archive": [self.entry] if include_cycle else [],
            "catalogue_verification": {"coverage_end": iso_z(end)},
        }
        atomic_write_json(root / "manifest.json", manifest)
        publish_client_manifests(root, manifest)

    def snapshot(self):
        paths = ("manifest.json", ARCHIVE_CLIENT_MANIFEST, LATEST_CLIENT_MANIFEST, FULL, TRACKS)
        return {name: (self.root / name).read_bytes() for name in paths}

    def assert_published_match(self):
        manifest = json.loads((self.root / "manifest.json").read_text())
        archive = refresh.read_payload(self.root / ARCHIVE_CLIENT_MANIFEST)
        latest = refresh.read_payload(self.root / LATEST_CLIENT_MANIFEST)
        self.assertEqual(archive["archive"], manifest["archive"])
        self.assertEqual(latest["catalogue_verification"], manifest["catalogue_verification"])
        self.assertEqual(manifest["catalogue_verification"]["coverage_end"], iso_z(END))
        row, = archive["archive"]
        self.assertEqual(row["verification_status"], "matched")
        self.assertEqual(row["verification_labels"], ["ERA5 test track 7"])
        self.assertIn("era5 test track 7", row["search_text"])
        self.assertEqual((row["members_available"], row["members_expected"]), (30, 31))
        full = refresh.read_payload(self.root / FULL)
        self.assertEqual(full["verification"]["matches"][0]["era5_track_id"], 7)
        self.assertEqual(full["weather"], self.payload["weather"])
        self.assertEqual(refresh.read_payload(self.root / TRACKS), compact_track_payload(full))

    def test_refresh_updates_both_payloads_and_indexes_only_at_publication(self):
        self.entry.pop("members_available")
        self.entry.pop("members_expected")
        self.seed(self.root)
        original = self.snapshot()
        result = refresh.prepare_entry(self.entry)
        self.assertEqual(self.snapshot(), original)
        refresh.publish(self.root, self.staging, [result], self.verifier)
        self.assert_published_match()
        for path, content in original.items():
            self.assertEqual((self.staging / "previous" / path).read_bytes(), content)

    def test_match_window_includes_boundaries_and_older_pending_cycles_only(self):
        for hour, status, expected in (
            (-1, "matched", False), (-1, PENDING, True), (0, "no_match", True),
            (6, PENDING, True), (7, PENDING, False),
        ):
            with self.subTest(hour=hour, status=status):
                row = {"verification_status": status, "valid_end_utc": iso_z(START + timedelta(hours=hour))}
                self.assertEqual(refresh.needs_match(row, START, END), expected)

    def test_counts_outside_coverage_need_only_the_sidecar_and_no_rewrite(self):
        row = dict(self.entry, valid_end_utc=iso_z(END + timedelta(hours=1)))
        self.assertIsNone(refresh.prepare_entry(row))
        row.pop("members_expected")
        atomic_write_json_gz(self.root / TRACKS, compact_track_payload(self.payload))
        _, _, writes, updates = refresh.prepare_entry(row)
        self.assertEqual(writes, [])
        self.assertEqual(updates, {"members_available": 30, "members_expected": 31})

    def test_index_cannot_claim_a_longer_forecast_is_ready_to_match(self):
        self.payload["horizon_hours"] = 7
        self.seed(self.root)
        with self.assertRaisesRegex(ValueError, "Lead axis"):
            refresh.prepare_entry(self.entry)

    def test_concurrent_sidecar_replacement_stops_publication(self):
        self.seed(self.root)
        result = refresh.prepare_entry(self.entry)
        atomic_write_json_gz(self.root / TRACKS, {"replacement": True})
        current = self.snapshot()
        with self.assertRaisesRegex(RuntimeError, "Source changed"):
            refresh.publish(self.root, self.staging, [result], self.verifier)
        self.assertEqual(self.snapshot(), current)

    def test_pending_tigge_cycle_arriving_while_staging_requires_a_retry(self):
        self.seed(self.root)
        result = refresh.prepare_entry(self.entry)
        manifest = json.loads((self.root / "manifest.json").read_text())
        arriving = dict(self.entry, model="tigge-jma", url="tigge/jma.json.gz",
                        tracks_url="tigge/jma.tracks.json.gz")
        manifest["tigge_archive"] = [arriving]
        atomic_write_json(self.root / "manifest.json", manifest)
        publish_client_manifests(self.root, manifest)
        current = self.snapshot()
        with self.assertRaisesRegex(RuntimeError, "Eligible forecast arrived during staging"):
            refresh.publish(self.root, self.staging, [result], self.verifier)
        self.assertEqual(self.snapshot(), current)

    def test_stale_refresh_cannot_shorten_coverage(self):
        self.seed(self.root, END + timedelta(hours=1))
        original = self.snapshot()
        with self.assertRaisesRegex(ValueError, "shorten catalogue coverage"):
            refresh.publish(self.root, self.staging, [refresh.prepare_entry(self.entry)], self.verifier)
        self.assertEqual(self.snapshot(), original)

    def test_failed_client_publication_restores_all_five_files(self):
        self.seed(self.root)
        original = self.snapshot()
        result = refresh.prepare_entry(self.entry)

        def fail_after_latest(root, manifest):
            atomic_write_json_gz(root / LATEST_CLIENT_MANIFEST, {"partial": True})
            raise OSError("publication interrupted")

        with patch.object(refresh, "publish_client_manifests", fail_after_latest):
            with self.assertRaisesRegex(OSError, "publication interrupted"):
                refresh.publish(self.root, self.staging, [result], self.verifier)
        self.assertEqual(self.snapshot(), original)

    def merge_sources(self, *sources):
        script = self.temp / "forecast_pipeline" / "merge_archives.py"
        args = [str(script), "--target", str(self.root), *map(str, sources)]
        with patch.object(merge_archives, "__file__", str(script)), patch.object(sys, "argv", args):
            merge_archives.main()

    def merge_late_job(self):
        self.seed(self.staging)
        self.merge_sources(self.staging)

    def test_subset_retry_reports_missing_and_partial_runs_across_parent_plan(self):
        self.seed(self.root, include_cycle=False)
        self.seed(self.staging)
        first = {"model": "aigefs", "cycle": "2026060100", "horizon_hours": 6}
        other = dict(first, cycle="2026060112")
        parent = {"manifest_key": "dynamical_archive", "schema": "mla-dynamical-plan-v1",
                  "cycles": [first, other]}
        plan = self.temp / "retry.json"
        atomic_write_json(plan, {"cycles": [first], "coverage_plan": parent})
        self.merge_sources(self.staging, "--plan", plan)
        record = json.loads((self.root / "manifest.json").read_text())["dynamical_archive"]
        self.assertEqual(record["planned_cycles"], 2)
        self.assertEqual(record["available_cycles"], 1)
        self.assertEqual(record["missing_cycles"], ["aigefs:2026060112"])
        self.assertEqual(record["partial_cycles"], ["aigefs:2026060100"])
        self.assertEqual(record["status"], "incomplete")
        self.assertNotIn("coverage_plan", record)

    def test_invalid_second_source_does_not_replace_an_existing_cycle(self):
        self.seed(self.root)
        original = self.snapshot()
        first, second = self.temp / "first", self.temp / "second"
        self.payload["members"]["available"] = 31
        self.entry = archive_manifest_entry(self.payload, FULL, TRACKS)
        self.seed(first)
        self.payload["tracking_qa"] = {"internal": True}
        self.seed(second)
        runtime = self.temp / "runtime"
        runtime.mkdir()
        with patch.dict(os.environ, LPS_FORECAST_RUNTIME_ROOT=str(runtime)):
            with self.assertRaisesRegex(ValueError, "internal tracking QA"):
                self.merge_sources(first, second)
        self.assertEqual(self.snapshot(), original)
        self.assertEqual(list(runtime.iterdir()), [])

    def test_weaker_second_source_cannot_displace_a_staged_improvement(self):
        self.seed(self.root, include_cycle=False)
        first, second = self.temp / "first", self.temp / "second"
        self.seed(first)
        self.payload["members"]["available"] = 29
        self.entry = archive_manifest_entry(self.payload, FULL, TRACKS)
        self.seed(second)
        self.merge_sources(first, second)
        row, = refresh.read_payload(self.root / ARCHIVE_CLIENT_MANIFEST)["archive"]
        self.assertEqual(row["members_available"], 30)
        for path in (FULL, TRACKS):
            self.assertEqual(refresh.read_payload(self.root / path)["members"]["available"], 30)

    def test_failed_merge_install_restores_indexes_and_removes_new_cycles(self):
        self.seed(self.root, include_cycle=False)
        indexes = ("manifest.json", ARCHIVE_CLIENT_MANIFEST, LATEST_CLIENT_MANIFEST)
        original = {path: (self.root / path).read_bytes() for path in indexes}
        replace = os.replace

        def interrupt_archive_index(source, destination):
            if destination == self.root / ARCHIVE_CLIENT_MANIFEST:
                raise OSError("archive index unavailable")
            replace(source, destination)

        with patch.object(os, "replace", interrupt_archive_index):
            with self.assertRaisesRegex(OSError, "archive index unavailable"):
                self.merge_late_job()
        for path, content in original.items():
            self.assertEqual((self.root / path).read_bytes(), content)
        self.assertFalse((self.root / FULL).exists())
        self.assertFalse((self.root / TRACKS).exists())

    def test_merge_uses_private_storage_outside_the_public_archive(self):
        self.seed(self.root, include_cycle=False)
        runtime = self.temp / "runtime"
        runtime.mkdir()
        install = merge_archives.publish_staged

        def check_storage(target, staging, files):
            self.assertEqual(staging.parent.parent, runtime)
            self.assertEqual(staging.parent.stat().st_mode & 0o077, 0)
            self.assertFalse((target / FULL).exists())
            install(target, staging, files)

        with patch.dict(os.environ, LPS_FORECAST_RUNTIME_ROOT=str(runtime)):
            with patch.object(merge_archives, "publish_staged", check_storage):
                self.merge_late_job()
        self.assertEqual(list(runtime.iterdir()), [])
        with patch.dict(os.environ, LPS_FORECAST_RUNTIME_ROOT=str(self.root)):
            self.assertEqual(merge_archives.staging_parent(self.root), self.root.parent)

    def test_late_backfill_uses_public_coverage_and_recomputes_pending_matches(self):
        self.seed(self.root, END, include_cycle=False)
        self.merge_late_job()
        self.assert_published_match()
        self.assertEqual(refresh.read_payload(self.staging / FULL), self.payload)

    def test_future_cycle_stays_pending_through_merge_and_refresh(self):
        self.payload["horizon_hours"] = 7
        self.payload["valid_times"].append(iso_z(END + timedelta(hours=1)))
        self.entry = archive_manifest_entry(self.payload, FULL, TRACKS)
        self.seed(self.root, END, include_cycle=False)
        self.merge_late_job()
        self.assertIsNone(refresh.prepare_entry(self.entry))
        refresh.publish(self.root, self.staging, [], self.verifier)
        row, = refresh.read_payload(self.root / ARCHIVE_CLIENT_MANIFEST)["archive"]
        self.assertEqual(row["verification_status"], PENDING)
        self.assertEqual(refresh.read_payload(self.root / FULL), self.payload)

    def test_late_backfill_rejects_a_payload_extending_beyond_its_index(self):
        self.seed(self.root, END, include_cycle=False)
        original = (self.root / "manifest.json").read_bytes()
        self.payload["horizon_hours"] = 7
        with self.assertRaisesRegex(ValueError, "Lead axis differs from the index"):
            self.merge_late_job()
        self.assertEqual((self.root / "manifest.json").read_bytes(), original)
        self.assertFalse((self.root / FULL).exists())
        self.assertFalse((self.root / TRACKS).exists())

    def test_late_backfill_refuses_a_local_catalogue_older_than_public_coverage(self):
        self.seed(self.root, END + timedelta(hours=1), include_cycle=False)
        original = (self.root / "manifest.json").read_bytes()
        with self.assertRaisesRegex(RuntimeError, "predates the public archive"):
            self.merge_late_job()
        self.assertEqual((self.root / "manifest.json").read_bytes(), original)
        self.assertFalse((self.root / FULL).exists())
        self.assertFalse((self.root / TRACKS).exists())


if __name__ == "__main__":
    unittest.main()
