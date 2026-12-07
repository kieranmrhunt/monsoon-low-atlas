"""TIGGE GRIB identity and conservative duplicate handling."""

from __future__ import annotations

import tempfile
import unittest
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import numpy as np

from forecast_pipeline.forecast_core import GridField
from forecast_pipeline.sources import DownloadError, TiggeAdapter


class TiggeFieldTests(unittest.TestCase):
    cycle = datetime(2016, 7, 9, 12, tzinfo=UTC)

    def message(self, raw=b"GRIB-identical-message-7777", **overrides):
        return {
            "dataDate": 20160709, "dataTime": 1200,
            "type": "pf", "perturbationNumber": 1,
            "endStep": 0, "shortName": "msl", "level": 0,
            "raw": raw, **overrides,
        }

    def read(self, file_messages):
        """Mock only ecCodes I/O; exercise the production identity/dedup logic."""
        stack = ExitStack()
        self.addCleanup(stack.close)
        directory = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        paths, stream_items = [], []
        for index, messages in enumerate(file_messages):
            path = directory / f"{index}.grib"
            path.touch()
            paths.append(path)
            stream_items.extend([*messages, None])
        stack.enter_context(patch("forecast_pipeline.sources.codes_grib_new_from_file", side_effect=stream_items))
        stack.enter_context(patch("forecast_pipeline.sources.codes_get", side_effect=lambda h, k: h[k]))
        stack.enter_context(patch("forecast_pipeline.sources.codes_get_message", side_effect=lambda h: h["raw"]))
        self.release = stack.enter_context(patch("forecast_pipeline.sources.codes_release"))
        self.decode = stack.enter_context(patch(
            "forecast_pipeline.sources.decode_grib_message",
            return_value=GridField(np.ones((2, 2), dtype=np.float32), "msl", "Pa", "0", "1"),
        ))
        return TiggeAdapter._read_fields(paths, self.cycle)

    def test_identical_messages_are_decoded_once_and_counted(self):
        first = self.message()
        with self.assertLogs("mla.forecast.sources", level="WARNING") as logs:
            fields = self.read([[first, self.message(), self.message()]])
        self.assertEqual(set(fields), {("p01", 0, "msl", 0)})
        self.assertEqual(self.decode.call_count, 1)
        self.assertEqual(self.release.call_count, 3)
        self.assertIn("Ignored 2 byte-identical duplicate", logs.output[0])

    def test_identical_duplicates_across_input_files_are_safe(self):
        with self.assertLogs("mla.forecast.sources", level="WARNING"):
            fields = self.read([[self.message()], [self.message()]])
        self.assertEqual(len(fields), 1)
        self.assertEqual(self.decode.call_count, 1)
        self.assertEqual(self.release.call_count, 2)

    def test_different_messages_for_same_field_still_fail(self):
        # The decoder is deliberately configured to return the same array:
        # decoded/resampled equality must not mask a raw-message conflict.
        with self.assertRaisesRegex(DownloadError, "Conflicting duplicate TIGGE field"):
            self.read([[self.message(), self.message(b"GRIB-different-message-7777")]])
        self.assertEqual(self.decode.call_count, 1)
        self.assertEqual(self.release.call_count, 2)

    def test_other_members_leads_and_levels_are_not_discarded(self):
        messages = [self.message(), self.message(perturbationNumber=2),
                    self.message(type="cf"), self.message(endStep=6),
                    self.message(shortName="u", level=850),
                    self.message(shortName="u", level=700)]
        fields = self.read([messages])
        self.assertEqual(len(fields), 6)
        self.assertIn(("c00", 0, "msl", 0), fields)
        self.assertIn(("p02", 0, "msl", 0), fields)
        self.assertIn(("p01", 6, "msl", 0), fields)
        self.assertEqual(self.decode.call_count, 6)
        self.assertEqual(self.release.call_count, 6)

    def test_duplicate_does_not_bypass_cycle_validation(self):
        for override in ({"dataDate": 20160710}, {"dataTime": 0}):
            with self.subTest(override=override), self.assertRaisesRegex(DownloadError, "header date disagrees"):
                self.read([[self.message(), self.message(**override)]])
            self.assertEqual(self.decode.call_count, 1)
            self.assertEqual(self.release.call_count, 2)


if __name__ == "__main__":
    unittest.main()
