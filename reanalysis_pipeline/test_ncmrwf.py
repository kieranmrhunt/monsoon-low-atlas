from __future__ import annotations

import unittest
import tempfile
import zipfile
from pathlib import Path

import requests

from reanalysis_pipeline.ncmrwf import (
    month_days,
    download_completed,
    plan_surface_pressure_repairs,
    read_ledger,
    request_key,
    request_payload,
    write_ledger,
)


class NCMRWFRequestTests(unittest.TestCase):
    def test_pressure_payload_matches_portal_normalisation(self) -> None:
        payload = request_payload("pressure", 2016, 7, days=("01",))
        self.assertEqual(payload["dataset_type"], "prl")
        self.assertEqual(payload["pressure_level"], ["850_hpa", "700_hpa", "500_hpa"])
        self.assertEqual(payload["time"], ["00", "03", "06", "09", "12", "15", "18", "21"])
        self.assertEqual(payload["area"], {"north": 45, "south": -15, "east": 120, "west": 45})

    def test_surface_payload_has_only_tracking_fields(self) -> None:
        payload = request_payload("surface", 2016, 7, days=("01",))
        self.assertEqual(payload["dataset_type"], "2df")
        self.assertEqual(
            payload["variables"],
            ["UGRD-10m", "VGRD-10m", "PRMSL-msl", "PRES-sfc", "APCP-sfc"],
        )

    def test_legacy_surface_request_gets_narrow_repair(self) -> None:
        days = list(month_days(1985, 7))
        legacy = {
            "requests": {
                "imdaa-surface-198507-all": {
                    "kind": "surface", "year": 1985, "month": 7,
                    "days": days, "sha256": "abc",
                    "payload": {"variables": ["UGRD-10m", "PRMSL-msl", "APCP-sfc"]},
                }
            }
        }
        repairs = list(plan_surface_pressure_repairs(legacy))
        self.assertEqual(len(repairs), 1)
        self.assertEqual(repairs[0][0], "imdaa-surface-pressure-198507-all")
        self.assertEqual(repairs[0][4]["variables"], ["PRES-sfc"])
        legacy["requests"][repairs[0][0]] = {"status": "submitted"}
        self.assertEqual(list(plan_surface_pressure_repairs(legacy)), [])

    def test_calendar_and_key_are_deterministic(self) -> None:
        self.assertEqual(len(month_days(2020, 2)), 29)
        self.assertEqual(request_key("surface", 2016, 7, ("01",)), "imdaa-surface-201607-01")

    def test_invalid_day_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            request_payload("pressure", 2019, 2, days=("29",))

    def test_failed_zip_does_not_stall_other_downloads(self) -> None:
        class Client:
            def download(self, job_id: int, destination: Path) -> Path:
                if job_id == 1:
                    raise requests.exceptions.ChunkedEncodingError("interrupted")
                destination.parent.mkdir(parents=True, exist_ok=True)
                with zipfile.ZipFile(destination, "w") as archive:
                    archive.writestr("test.txt", "ok")
                return destination

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ledger_path = root / "ledger.json"
            write_ledger(ledger_path, {
                "schema": "lps-atlas-imdaa-rds-v1",
                "requests": {
                    "imdaa-pressure-198507-all": {
                        "year": 1985, "month": 7, "job_id": 1, "status": "completed"
                    },
                    "imdaa-surface-198507-all": {
                        "year": 1985, "month": 7, "job_id": 2, "status": "completed"
                    },
                },
            })
            self.assertEqual(download_completed(ledger_path, root / "raw", client=Client()), 1)
            records = read_ledger(ledger_path)["requests"]
            self.assertIn("download_error", records["imdaa-pressure-198507-all"])
            self.assertIn("sha256", records["imdaa-surface-198507-all"])


if __name__ == "__main__":
    unittest.main()
