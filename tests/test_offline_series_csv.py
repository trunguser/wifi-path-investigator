import csv
import unittest

from offline_series_csv import render
from test_wifi_radio_series import snapshot
from wifi_radio import unavailable
from wifi_radio_series import collect_series


def fixture():
    rows = iter([snapshot(), unavailable("measurements_unavailable")])
    return collect_series(2, 0, collector=lambda: next(rows), sleeper=lambda _: None,
                          monotonic=lambda: 1)


class ExportTests(unittest.TestCase):
    def test_round_trip_and_missing_cells(self):
        report = fixture()
        report["observations"][0]["note"] = "private-marker"
        output = render(report)
        first, second = csv.DictReader(output.splitlines())
        self.assertEqual(first["rssi_dbm"], "-58")
        self.assertEqual(second["reason_code"], "measurements_unavailable")
        self.assertEqual(second["channel"], "")
        self.assertEqual(second["elapsed_offset_seconds"], "0")
        self.assertNotIn("private-marker", output)

    def test_reject_invalid_late_row(self):
        for field, value in (("sample_index", 1), ("elapsed_offset_seconds", -1),
                             ("reason_code", "unknown"), ("available", True)):
            report = fixture()
            report["observations"][1][field] = value
            with self.assertRaises(ValueError):
                render(report)
