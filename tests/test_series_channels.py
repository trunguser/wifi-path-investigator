import unittest

from test_wifi_radio_series import snapshot
from wifi_radio import unavailable
from wifi_radio_series import collect_series


def summarize(*rows):
    sequence = iter(rows)
    return collect_series(len(rows), 0, collector=lambda: next(sequence), sleeper=lambda _: None)


class ReportTests(unittest.TestCase):
    def test_repeated_values_and_gaps(self):
        report = summarize(snapshot(), snapshot(), snapshot(channel=149),
                           unavailable("measurements_unavailable"), snapshot())
        self.assertEqual(report["channel_comparisons"], {
            "comparable_pairs": 2,
            "changes": [{"from_sample": 2, "to_sample": 3, "from_channel": 44, "to_channel": 149}],
        })

    def test_no_comparison_across_a_gap(self):
        report = summarize(snapshot(), unavailable("measurements_unavailable"), snapshot(channel=149))
        self.assertEqual(report["channel_comparisons"], {"comparable_pairs": 0, "changes": []})
