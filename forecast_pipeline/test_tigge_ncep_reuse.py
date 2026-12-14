"""Exercise GEFS reuse without fetching NOAA data or altering a published archive."""

import copy
import gzip
import hashlib
import json
import stat
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from forecast_pipeline.archive import archive_manifest_entry, archive_payload
from forecast_pipeline.forecast_core import (
    atomic_write_json, atomic_write_json_gz, compact_track_payload, validate_cycle_payload,
)
from forecast_pipeline.tigge_ncep_reuse import VIRTUAL_SOURCE, gefs_template, reuse


class NcepReuseTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(TemporaryDirectory()))
        self.root, self.stage = base / "public", base / "private"
        self.cycle = "2026070100"
        self.path = f"archive/gefs/{self.cycle}.json.gz"
        self.sidecar = f"archive/gefs/{self.cycle}.tracks.json.gz"
        self.verifier = Mock(coverage_end="2026-09-30T23:00:00Z")
        self.verifier.verification.return_value = {"status": "no_match", "tracks": [], "matches": []}
        self.plan = {"schema": "mla-forecast-tigge-plan-v1", "cycles": [
            {"model": "tigge-ncep", "cycle": self.cycle, "horizon_hours": 384, "valid_time_count": 65},
            {"model": "tigge-ncep", "cycle": "2026070112", "horizon_hours": 384},
            {"model": "tigge-ecmwf", "cycle": self.cycle, "horizon_hours": 360},
            {"model": "tigge-ncep", "cycle": "2025060100", "horizon_hours": 384},
        ]}
        data = gefs_template(self.cycle)
        data["tracks"] = [{"id": "c00-T01", "member": "c00", "points": [[0, 80, 20], [1, 80.2, 20]]}]
        data["systems"] = [{"id": "S01", "track_ids": ["c00-T01"], "members": ["c00"], "member_count": 1}]
        data["weather"] = {name: {"shape": [65, 61, 76], "data": "example"} for name in ("precipitation", "vorticity")}
        data["qa"] = validate_cycle_payload(data)
        self.data = archive_payload(data, self.verifier, include_weather=True)
        self.write_source(self.data)

    def write_source(self, data, *, published=False):
        atomic_write_json_gz(self.root / self.path, data)
        atomic_write_json_gz(self.root / self.sidecar, compact_track_payload(data))
        atomic_write_json(self.root / "manifest.json", {
            "schema": "mla-forecast-manifest-v1",
            "archive": [archive_manifest_entry(data, self.path, self.sidecar)],
            "tigge_archive": [{"model": "tigge-ncep", "cycle": self.cycle}] if published else [],
            "catalogue_verification": {"coverage_end": self.verifier.coverage_end},
        })

    def run_plan(self, **kwargs):
        return reuse(self.root, self.plan, 2026, self.verifier, **kwargs)

    def test_dry_run_then_stage_preserves_source_tracks_and_operational_files(self):
        snapshot = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        result = self.run_plan()
        self.assertEqual((result["planned"], result["eligible"], result["staged"]), (2, 1, 0))
        self.assertEqual(result["skipped"], {"2026070112": "Missing GEFS run"})
        self.assertFalse(self.stage.exists())
        self.assertFalse((self.root / "tigge").exists())
        result = self.run_plan(stage=self.stage)
        self.assertEqual(result["staged"], 1)
        self.assertEqual((self.stage / "jobs.tsv").read_text(), "1\ttigge-ncep\t2026070112\t384\t0\n")
        self.assertEqual(stat.S_IMODE(self.stage.stat().st_mode), 0o700)
        entry, = json.loads((self.stage / "manifest.json").read_text())["tigge_archive"]
        self.assertEqual(entry["url"], f"tigge/tigge-ncep/{self.cycle}.json.gz")
        self.assertEqual(entry["tracks_url"], entry["url"])
        data = json.loads(gzip.decompress((self.stage / entry["url"]).read_bytes()))
        self.assertEqual(entry, archive_manifest_entry(data, entry["url"]))
        self.assertEqual(data["model"]["id"], "tigge-ncep")
        for field in ("tracks", "systems", "source", "model_version", "method", "members", "valid_times"):
            self.assertEqual(data[field], self.data[field])
        self.assertNotIn("weather", data)
        self.assertEqual(data["archive_reuse"]["sha256"], hashlib.sha256(snapshot[self.root / self.path]).hexdigest())
        self.assertEqual(snapshot, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})
        with self.assertRaises(FileExistsError):
            self.run_plan(stage=self.stage)
        with self.assertRaises(ValueError):
            self.run_plan(stage=self.root / "private")

    def test_virtual_grib_requires_explicit_choice_and_keeps_provider(self):
        self.data["source"] = VIRTUAL_SOURCE.copy()
        self.write_source(self.data)
        self.assertEqual(self.run_plan()["eligible"], 0)
        result = self.run_plan(stage=self.stage, include_dynamical=True)
        self.assertEqual(result["staged"], 1)
        path = self.stage / f"tigge/tigge-ncep/{self.cycle}.json.gz"
        self.assertEqual(json.loads(gzip.decompress(path.read_bytes()))["source"], VIRTUAL_SOURCE)

    def test_refuse_inconsistent_metadata_even_if_index_and_map_agree(self):
        for field, change in (
            ("members", {"ids": ["c00"] + ["p01"] * 30}),
            ("method", {"parameter_sha256": "wrong"}),
            ("method", {"minimum_published_support_hours": 99}),
            ("model_version", {"label": "unknown"}),
            ("model", {"id": "gefs-extended"}),
            ("source", {"service": "unknown"}),
            ("source", {"gap_reconstruction": {"p01": [12]}}),
            ("qa", {"status": "failed"}),
            ("grid", {"west": 40}),
            ("archive_coverage", {"published_track_count": 0}),
        ):
            with self.subTest(field=field, change=change):
                invalid = copy.deepcopy(self.data)
                invalid[field].update(change)
                self.write_source(invalid)
                self.assertEqual(self.run_plan(include_dynamical=True)["eligible"], 0)

    def test_lead_gaps_map_disagreement_and_published_cases_are_skipped(self):
        self.plan["cycles"][0]["horizon_hours"] = 240
        self.assertEqual(self.run_plan()["eligible"], 0)
        self.plan["cycles"][0]["horizon_hours"] = 384
        atomic_write_json_gz(self.root / self.sidecar, {})
        self.assertEqual(self.run_plan()["eligible"], 0)
        self.data["valid_times"].pop(6)
        self.write_source(self.data)
        self.assertEqual(self.run_plan()["eligible"], 0)
        self.write_source(self.data, published=True)
        result = self.run_plan()
        self.assertEqual(result["already_published"], 1)
        self.assertNotIn(self.cycle, result["skipped"])
