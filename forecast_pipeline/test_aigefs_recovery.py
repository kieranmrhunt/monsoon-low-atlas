"""Regression checks for the NOMADS member numbering and partial-cycle recovery."""

from datetime import UTC, datetime
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import numpy as np

from . import aigefs_shards, merge_runs, sources
from .merge_runs import aigefs_would_regress
from .sources import AIGEFS_MEMBERS, NcepAdapter


class AigefsRecoveryTests(unittest.TestCase):
    def test_one_to_one_nomads_urls(self):
        adapter = NcepAdapter("aigefs")
        cycle = datetime(2026, 12, 13, 12, tzinfo=UTC)
        members = adapter._member_ids(cycle, None)
        self.assertEqual(members, [f"p{i:02d}" for i in range(31)])
        self.assertEqual(adapter._member_ids(cycle, 1), ["p00"])
        for number, member in enumerate(members):
            for group in ("pres", "sfc"):
                url, index = adapter._urls(cycle, 384, member, group)
                self.assertIn(f"/aigefs.20261213/12/mem{number:03d}/", url)
                self.assertEqual(index, url + ".idx")
        for member in ("p31", "p0", "p000", "c00", "det"):
            with self.assertRaises(ValueError):
                adapter._urls(cycle, 6, member, "sfc")
            with self.assertRaises(ValueError):
                aigefs_shards.build_member("2026121312", member, Path(f"{member}.npz"))

    def test_wrong_grib_member_or_inventory_cycle_is_not_interpolated(self):
        client = Mock()
        adapter = NcepAdapter("aigefs", client=client)
        cycle = datetime(2026, 12, 13, 12, tzinfo=UTC)
        for index_cycle, grib_member in (("2026121312", "1"), ("2026121318", "0")):
            client.text.return_value = f"1:0:d={index_cycle}:PRMSL:mean sea level:anl:P-ENS=0"
            with (
                patch.object(sources, "decode_grib_message", return_value=Mock(member=grib_member)),
                self.assertRaises(sources.AigefsIdentityError),
            ):
                adapter._load_member(cycle, [0], "p00")

    def test_zero_member_keeps_its_identity_and_rejects_mislabelled_shards(self):
        cycle = "2026121312"
        result = {
            "member": "p00", "tracking_qa": {"member": "p00"}, "tracks": [],
            "vorticity": np.ones((2, 2, 3)), "precipitation": np.zeros((2, 2, 3)),
        }
        with (
            TemporaryDirectory() as directory,
            patch.object(NcepAdapter, "cycle_complete", return_value=True),
            patch.object(NcepAdapter, "_load_member", return_value=result) as load,
            patch.object(aigefs_shards, "available_forecast_steps", return_value=[0, 6]),
            patch.object(aigefs_shards, "GRID_LATS", [0, 1]),
            patch.object(aigefs_shards, "GRID_LONS", [0, 1, 2]),
        ):
            path = Path(directory) / "p00.npz"
            aigefs_shards.build_member(cycle, "p00", path)
            self.assertEqual(load.call_args.args[-1], "p00")
            original_inode = path.stat().st_ino
            aigefs_shards.build_member(cycle, "p00", path)
            self.assertEqual(path.stat().st_ino, original_inode)
            load.assert_called_once()
            self.assertEqual(aigefs_shards.read_member(path, cycle)["member"], "p00")
            with self.assertRaisesRegex(ValueError, "Duplicate"):
                aigefs_shards.combined_payload(cycle, [path, path], minimum_members=1)
            with self.assertRaisesRegex(ValueError, "belongs to"):
                aigefs_shards.read_member(path, "2026121318")
            renamed = path.rename(path.with_name("p01.npz"))
            with self.assertRaisesRegex(ValueError, "mismatch"):
                aigefs_shards.read_member(renamed, cycle)
            result["vorticity"][0, 0, 0] = np.nan
            with self.assertRaisesRegex(ValueError, "grid"):
                aigefs_shards.build_member(cycle, "p00", path)
            self.assertFalse(path.exists())

    def test_publisher_preserves_existing_members_and_leads(self):
        cycle = "2026121312"
        relative = f"archive/aigefs/{cycle}.json.gz"

        def write(root, ids, steps=(0, 6)):
            path = root / relative
            path.parent.mkdir(exist_ok=True, parents=True)
            payload = {
                "schema": "mla-forecast-archive-cycle-v1",
                "model": {"id": "aigefs"}, "cycle": cycle, "steps": steps,
                "qa": {"status": "warning"},
                "members": {"expected": 31, "available": len(ids), "ids": ids},
            }
            path.write_bytes(gzip.compress(json.dumps(payload).encode()))
            return {"url": relative, "cycle": cycle, "members_available": len(ids)}

        with TemporaryDirectory() as directory:
            source = Path(directory) / "stage"
            target = Path(directory) / "public"
            write(target, AIGEFS_MEMBERS[1:])
            full = write(source, AIGEFS_MEMBERS)
            self.assertFalse(aigefs_would_regress(source, target, full))
            partial = write(source, AIGEFS_MEMBERS[:-1])
            self.assertTrue(aigefs_would_regress(source, target, partial))
            shortened = write(source, AIGEFS_MEMBERS, steps=[0])
            self.assertTrue(aigefs_would_regress(source, target, shortened))
            invalid = write(source, ["p31"])
            with self.assertRaises(ValueError):
                aigefs_would_regress(source, target, invalid)

    def test_late_job_cannot_revert_catalogue_or_archive_verification(self):
        with TemporaryDirectory() as directory:
            target = Path(directory) / "public"
            source = Path(directory) / "stage"
            for path, status, year in (
                (target, "matched", "2026"), (source, "pending_catalogue_extension", "2025")
            ):
                path.mkdir()
                manifest = {
                    "schema": "mla-forecast-manifest-v1",
                    "catalogue_verification": {"coverage_end": f"{year}-09-30T23:00:00Z"},
                    "archive": [{
                        "model": "aigfs", "cycle": "2026090100",
                        "verification_status": status, "url": "archive/aigfs/2026090100.json.gz",
                    }],
                }
                (path / "manifest.json").write_text(json.dumps(manifest))
            with (
                patch("sys.argv", [
                    "merge_runs", "--partial", "--keep-staging", "--run-root", str(source),
                    "--target", str(target),
                ]),
                patch.object(merge_runs, "publish_client_manifests"),
                patch.object(merge_runs, "copy_payload") as copy,
            ):
                merge_runs.main()
            copy.assert_not_called()
            published = json.loads((target / "manifest.json").read_text())
            self.assertEqual(published["catalogue_verification"]["coverage_end"], "2026-09-30T23:00:00Z")
            self.assertEqual(published["archive"][0]["verification_status"], "matched")
