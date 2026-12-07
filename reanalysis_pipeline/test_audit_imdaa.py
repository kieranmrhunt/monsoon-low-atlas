from __future__ import annotations

import tempfile
import unittest
import zipfile
from pathlib import Path

from .audit_imdaa import audit_month, expected_stamps


class ImdaaAuditTest(unittest.TestCase):
    def test_six_hourly_analyses_and_surface_pressure_repair(self) -> None:
        month = "198001"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root / "1980" / "01"
            folder.mkdir(parents=True)
            with zipfile.ZipFile(folder / f"imdaa-pressure-{month}-all.zip", "w") as archive:
                for field in ("UGRD", "VGRD", "TMP", "RH"):
                    for level in (850, 700, 500):
                        for stamp in expected_stamps(month, 6):
                            archive.writestr(f"{field}-{level}mb_{stamp}_test.nc", b"x")
            with zipfile.ZipFile(folder / f"imdaa-surface-{month}-all.zip", "w") as archive:
                for field in ("UGRD-10m", "VGRD-10m", "PRMSL-msl", "APCP-sfc"):
                    for stamp in expected_stamps(month, 3):
                        archive.writestr(f"{field}_{stamp}_test.nc", b"x")
            self.assertEqual(audit_month(root, month)["products"]["pressure"]["status"], "ready")
            self.assertEqual(audit_month(root, month)["products"]["surface"]["missing_groups"], ["PRES-sfc"])
            with zipfile.ZipFile(folder / f"imdaa-surface-pressure-{month}-all.zip", "w") as archive:
                for stamp in expected_stamps(month, 3):
                    archive.writestr(f"PRES-sfc_{stamp}_test.nc", b"x")
            self.assertEqual(audit_month(root, month)["status"], "ready")


if __name__ == "__main__":
    unittest.main()
