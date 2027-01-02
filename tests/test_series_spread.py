import unittest

from test_wifi_radio_series import snapshot
from wifi_radio import unavailable
from wifi_radio_series import collect_series


def summarize(*rows):
    sequence = iter(rows)
    return collect_series(len(rows), 0, collector=lambda: next(sequence), sleeper=lambda _: None)


class ReportTests(unittest.TestCase):
    def test_extreme_value_and_gap(self):
        report = summarize(snapshot(-60), snapshot(-59), snapshot(-20),
                           unavailable("measurements_unavailable"))
        spread = report["median_absolute_deviation"]
        self.assertEqual(spread["rssi_dbm"], 1)
        self.assertEqual(spread["noise_dbm"], 0)
        self.assertNotIn("channel", spread)

    def test_fractional_and_insufficient_spread(self):
        report = summarize(snapshot(-60), snapshot(-59))
        self.assertEqual(report["median_absolute_deviation"]["rssi_dbm"], 0.5)
        missing = unavailable("measurements_unavailable")
        for other in (missing, snapshot()):
            spread = summarize(missing, other)["median_absolute_deviation"]
            self.assertTrue(all(value is None for value in spread.values()))
