from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from cmip6_pipeline.plan import PRESETS, PeriodPlan, build_plan
from cmip6_pipeline.source import RunSpec, SourceSegment


class PlanTest(unittest.TestCase):
    def test_next_wave_canaries_are_small_like_for_like_pairs(self) -> None:
        for name in (
            "miroc6-canary",
            "mpi-lr-canary",
            "mri-canary",
            "hadgem-ll-canary",
            "hadgem-mm-ssp126-canary",
            "hadgem-mm-ssp585-canary",
            "cmcc-sr5-canary",
        ):
            periods = PRESETS[name]()
            self.assertEqual(len(periods), 2)
            self.assertEqual(periods[0].spec.source_id, periods[1].spec.source_id)
            self.assertEqual(periods[0].spec.member_id, periods[1].spec.member_id)
            self.assertEqual((periods[0].core_start, periods[0].core_end), ("199006", "199009"))
            self.assertEqual((periods[1].core_start, periods[1].core_end), ("208006", "208009"))

    def test_hybrid_candidates_pair_matching_ssp245_members(self) -> None:
        for name, source, calendar in (("cmcc-sr5", "CMCC-CM2-SR5", "365_day"),):
            periods = PRESETS[f"{name}-paired"]()
            self.assertEqual([period.spec.source_id for period in periods], [source] * 2)
            self.assertEqual([period.spec.member_id for period in periods], ["r1i1p1f1"] * 2)
            self.assertEqual([period.calendar for period in periods], [calendar] * 2)
            self.assertEqual(periods[1].spec.experiment_id, "ssp245")
            self.assertEqual((periods[1].core_start, periods[1].core_end), ("207001", "209912"))
            self.assertEqual(periods[1].next_halo, "full")

    def test_archive_limited_candidates_have_canaries_only(self) -> None:
        cmcc = PRESETS["cmcc-esm2-canary"]()
        self.assertEqual((cmcc[1].core_start, cmcc[1].core_end), ("205006", "205009"))
        ipsl = PRESETS["ipsl-canary"]()
        self.assertEqual((ipsl[1].core_start, ipsl[1].core_end), ("205006", "205009"))
        self.assertNotIn("cmcc-esm2-paired", PRESETS)
        self.assertNotIn("ipsl-paired", PRESETS)

    def test_hadgem_pair_declares_native_360_day_calendar(self) -> None:
        periods = PRESETS["hadgem-ll-paired"]()
        self.assertEqual([period.calendar for period in periods], ["360_day", "360_day"])
        self.assertEqual((periods[1].core_start, periods[1].core_end), ("207001", "209912"))

    def test_hadgem_mm_scenario_pairs_are_like_for_like(self) -> None:
        for scenario in ("ssp126", "ssp585"):
            periods = PRESETS[f"hadgem-mm-{scenario}-paired"]()
            self.assertEqual([period.calendar for period in periods], ["360_day", "360_day"])
            self.assertEqual([period.spec.source_id for period in periods], ["HadGEM3-GC31-MM"] * 2)
            self.assertEqual([period.spec.member_id for period in periods], ["r1i1p1f3"] * 2)
            self.assertEqual(periods[1].spec.experiment_id, scenario)
            self.assertEqual((periods[1].core_start, periods[1].core_end), ("207001", "209912"))

    def test_mri_full_pair_uses_complete_late_century_boundary(self) -> None:
        periods = PRESETS["mri-paired"]()
        self.assertEqual((periods[0].core_start, periods[0].core_end), ("198101", "201012"))
        self.assertEqual((periods[1].core_start, periods[1].core_end), ("207001", "209912"))

    def test_highresmip_pairs_are_full_physics_like_for_like_runs(self) -> None:
        for name, source, member in (
            ("highres-cnrm", "CNRM-CM6-1", "r1i1p1f2"),
            ("highres-ecearth", "EC-Earth3P", "r1i1p2f1"),
            ("highres-ecearth-hr", "EC-Earth3P-HR", "r1i1p2f1"),
        ):
            periods = PRESETS[f"{name}-paired"]()
            self.assertEqual([period.spec.activity for period in periods], ["HighResMIP"] * 2)
            self.assertEqual([period.spec.source_id for period in periods], [source] * 2)
            self.assertEqual([period.spec.member_id for period in periods], [member] * 2)
            self.assertEqual([period.spec.grid_label for period in periods], ["gr"] * 2)
            self.assertEqual([period.spec.experiment_id for period in periods], ["hist-1950", "highres-future"])
            self.assertEqual((periods[0].core_start, periods[0].core_end), ("198101", "201012"))
            self.assertEqual((periods[1].core_start, periods[1].core_end), ("202001", "204912"))

            canary = PRESETS[f"{name}-canary"]()
            self.assertEqual((canary[0].core_start, canary[0].core_end), ("199006", "199009"))
            self.assertEqual((canary[1].core_start, canary[1].core_end), ("203006", "203009"))

    @patch("cmip6_pipeline.plan._verify_source_month")
    def test_full_and_boundary_halos_are_explicit(self, _verify: object) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            static = root / "static.nc"
            static.write_bytes(b"fixed")
            periods = [
                PeriodPlan(RunSpec("CMIP", "I", "M", "historical", "r1", "gn"), "200001", "200012", "full"),
                PeriodPlan(RunSpec("ScenarioMIP", "I", "M", "ssp245", "r1", "gn"), "209901", "209912", "boundary"),
            ]
            manifest = build_plan(root / "run", periods, badc_root=root / "badc", static_file=static)
            self.assertTrue(manifest.is_file())
            standard = (root / "run" / "standardise.tsv").read_text().splitlines()
            boundaries = (root / "run" / "aux-boundary.tsv").read_text().splitlines()
            detections = (root / "run" / "detect.tsv").read_text().splitlines()
            self.assertEqual(len(standard), 27)
            self.assertIn("199912", standard[0])
            self.assertTrue(any("200101" in row for row in standard))
            self.assertIn("2100-01-01T00:00:00", boundaries[0])
            self.assertEqual(len(detections), 24)

    @patch("cmip6_pipeline.plan._verify_source_month")
    def test_360_day_plan_uses_an_invertible_analysis_clock(self, _verify: object) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            static = root / "static.nc"
            static.write_bytes(b"fixed")
            period = PeriodPlan(
                RunSpec("CMIP", "MOHC", "HadGEM3-GC31-LL", "historical", "r1i1p1f3", "gn"),
                "198101",
                "201012",
                "full",
                "360_day",
            )
            build_plan(root / "run", [period], badc_root=root / "badc", static_file=static)
            plan_path = next((root / "run").glob("*/period-plan.json"))
            plan = json.loads(plan_path.read_text())
            self.assertEqual(plan["native_core_start"], "198101")
            self.assertEqual(plan["native_core_end"], "201012")
            self.assertEqual(plan["time_axis"]["calendar"], "360_day")
            elapsed = pd.Timestamp(plan["analysis_core_end_exclusive"]) - pd.Timestamp(
                plan["analysis_core_start"]
            )
            self.assertEqual(elapsed, pd.Timedelta(days=30 * 360))
            standard_row = (root / "run" / "standardise.tsv").read_text().splitlines()[0]
            self.assertTrue(standard_row.endswith("time-axis.json"))

    @patch("cmip6_pipeline.plan._verify_source_month")
    def test_cross_experiment_plan_uses_one_logical_period(self, verify: object) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            static = root / "static.nc"
            static.write_bytes(b"fixed")
            historical = RunSpec(
                "CMIP", "MOHC", "HadGEM3-GC31-LL", "historical", "r1i1p1f3", "gn"
            )
            scenario = RunSpec(
                "ScenarioMIP", "MOHC", "HadGEM3-GC31-LL", "ssp245", "r1i1p1f3", "gn"
            )
            period = PeriodPlan(
                scenario,
                "201001",
                "202912",
                "full",
                "360_day",
                (
                    SourceSegment(historical, "201001", "201412"),
                    SourceSegment(scenario, "201501", "202912"),
                ),
            )
            build_plan(root / "run", [period], badc_root=root / "badc", static_file=static)
            plan_path = next((root / "run").glob("*/period-plan.json"))
            plan = json.loads(plan_path.read_text())
            stitch_path = Path(plan["source_stitch"]["path"])
            self.assertTrue(stitch_path.is_file())
            self.assertEqual(plan["run"]["experiment_id"], "ssp245")
            rows = (root / "run" / "standardise.tsv").read_text().splitlines()
            self.assertTrue(all(str(stitch_path) in row for row in rows))
            verified_experiments = {call.args[1].experiment_id for call in verify.call_args_list}
            self.assertEqual(verified_experiments, {"historical", "ssp245"})


if __name__ == "__main__":
    unittest.main()
