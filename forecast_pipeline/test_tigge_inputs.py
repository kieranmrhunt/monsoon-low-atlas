"""Regression tests for permanent regional TIGGE input retention."""

from __future__ import annotations

import errno
import json
import os
import shutil
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from forecast_pipeline.tigge_inputs import archive_root, preserve_staging, retain_grib, retained_input, sha256
from forecast_pipeline.sources import TiggeAdapter


class TiggeInputTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.archive = self.root / "retained"
        self.environment = patch.dict(os.environ, {"LPS_TIGGE_INPUT_ARCHIVE": str(self.archive)})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.source = self.root / "all.grib"
        self.source.write_bytes(b"GRIB-regional-ensemble-fields-7777")
        self.model, self.cycle = "tigge-imd", "2025071200"
        self.adapter = TiggeAdapter(self.model)
        self.cycle_time = datetime(2025, 7, 12, tzinfo=UTC)
        self.request = self.adapter.ecds_request(self.cycle_time, [0, 6, 12])

    def retain(self, **kwargs):
        return retain_grib(self.source, self.model, self.cycle, **kwargs)

    def test_hardlink_survives_cache_and_staging_removal(self):
        target = self.retain(request=self.request)
        self.assertEqual(target.stat().st_ino, self.source.stat().st_ino)
        self.source.unlink()
        self.assertEqual(target.read_bytes(), b"GRIB-regional-ensemble-fields-7777")
        self.assertEqual(sha256(target), target.stem)

    def test_cross_filesystem_copy_is_verified(self):
        with patch("forecast_pipeline.tigge_inputs.os.link", side_effect=OSError(errno.EXDEV, "cross-device")):
            target = self.retain()
        self.assertNotEqual(target.stat().st_ino, self.source.stat().st_ino)
        self.assertEqual(target.read_bytes(), self.source.read_bytes())
        self.assertFalse(list(self.archive.rglob("*.part")))

    def test_failed_copy_never_allows_cleanup(self):
        with patch("forecast_pipeline.tigge_inputs.os.link", side_effect=OSError(errno.EXDEV, "cross-device")), patch("forecast_pipeline.tigge_inputs.shutil.copyfile", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                self.retain()
        self.assertTrue(self.source.exists())
        self.assertFalse(list(self.archive.rglob("*.grib")))

    def test_different_versions_are_retained_and_duplicates_deduplicated(self):
        first = self.retain(request=self.request)
        self.assertEqual(first, self.retain(request=self.request))
        # Replace rather than modify: cached GRIBs are immutable once validated.
        self.source.unlink()
        self.source.write_bytes(b"GRIB-longer-horizon-7777")
        second = self.retain()
        self.assertNotEqual(first, second)
        self.assertEqual(len(list(self.archive.rglob("*.grib"))), 2)
        self.assertEqual(len(json.loads(first.with_suffix(".json").read_text())["requests"]), 1)

    def test_parallel_retention_is_idempotent(self):
        with ThreadPoolExecutor(max_workers=4) as executor:
            targets = list(executor.map(lambda _: self.retain(request=self.request), range(8)))
        self.assertEqual(len(set(targets)), 1)
        self.assertEqual(len(list(self.archive.rglob("*.grib"))), 1)

    def test_provenance_omits_credentials_and_temporary_download_urls(self):
        target = self.retain(request={**self.request, "key": "secret"}, receipt={
            "job_id": "job", "checksum": "abc", "asset_url": "secret-url", "token": "secret",
        })
        metadata = json.loads(target.with_suffix(".json").read_text())
        self.assertEqual(metadata["receipts"], [{"job_id": "job", "checksum": "abc"}])
        self.assertNotIn("secret", json.dumps(metadata))

    def test_reuse_requires_coverage_fields_domain_and_all_members(self):
        target = self.retain(request=self.request)
        self.assertEqual(retained_input(self.model, self.cycle, self.request), target)
        shorter = {**self.request, "step": "0/6"}
        self.assertEqual(retained_input(self.model, self.cycle, shorter), target)
        for change in ({"step": "0/6/12/18"}, {"area": "90/0/-90/360"}, {"param": "130"}):
            self.assertIsNone(retained_input(self.model, self.cycle, {**self.request, **change}))
        metadata = json.loads(target.with_suffix(".json").read_text())
        metadata["requests"][0]["number"] = "1"
        target.with_suffix(".json").write_text(json.dumps(metadata))
        self.assertIsNone(retained_input(self.model, self.cycle, self.request))

    def test_corrupt_retained_file_is_not_reused(self):
        target = self.retain(request=self.request)
        target.write_bytes(b"X" * target.stat().st_size)
        self.assertIsNone(retained_input(self.model, self.cycle, self.request))

    def test_staging_cleanup_preserves_inputs_and_receipts(self):
        run = self.root / ".forecast-runs" / "test"
        source = run / "raw-tigge" / self.model / self.cycle / "all.grib"
        source.parent.mkdir(parents=True)
        source.write_bytes(self.source.read_bytes())
        (run / "ecds-recovery.json").write_text(json.dumps({"records": [{
            "model": self.model, "cycle": self.cycle, "request": self.request, "job_id": "job",
        }]}))
        targets = preserve_staging(run)
        shutil.rmtree(run)
        self.assertEqual(len(targets), 1)
        self.assertTrue(targets[0].exists())
        self.assertEqual(retained_input(self.model, self.cycle, self.request), targets[0])

    def test_staging_cannot_be_used_as_permanent_archive(self):
        with patch.dict(os.environ, {"LPS_TIGGE_INPUT_ARCHIVE": str(self.root / ".forecast-runs" / "bad")}):
            with self.assertRaises(ValueError):
                archive_root()
        with self.assertRaises(ValueError):
            preserve_staging(self.root)

    def test_invalid_identifiers_and_empty_files_are_rejected(self):
        for model, cycle in (("../escape", self.cycle), (self.model, "../../escape")):
            with self.assertRaises(ValueError):
                retain_grib(self.source, model, cycle)
        self.source.write_bytes(b"")
        with self.assertRaises(ValueError):
            self.retain()

    def test_adapter_preserves_direct_download_and_reuses_it_without_network(self):
        def retrieve(cycle, steps, target, *unused):
            target.write_bytes(self.source.read_bytes())
        with patch.dict(os.environ, {"LPS_TIGGE_DOWNLOAD_CACHE": ""}), patch.object(self.adapter, "resolve_cycle", return_value=self.cycle_time), patch.object(self.adapter, "_cma_cache_paths", return_value=[]), patch.object(self.adapter, "_read_fields", return_value={}), patch.object(self.adapter, "_member_ids", side_effect=RuntimeError("stop after retention")), patch.object(self.adapter, "_retrieve", side_effect=retrieve) as download:
            for _ in range(2):
                with self.assertRaisesRegex(RuntimeError, "stop after retention"):
                    self.adapter.build(self.cycle, [0, 6, 12])
            self.assertEqual(download.call_count, 1)
        self.assertEqual(len(list(self.archive.rglob("*.grib"))), 1)


if __name__ == "__main__":
    unittest.main()
