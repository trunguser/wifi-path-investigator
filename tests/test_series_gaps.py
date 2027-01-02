import unittest

from test_wifi_radio_series import snapshot
from wifi_radio import unavailable
from wifi_radio_series import collect_series


def summarize(*rows):
    sequence = iter(rows)
    return collect_series(len(rows), 0, collector=lambda: next(sequence), sleeper=lambda _: None)


class ReportTests(unittest.TestCase):
    def test_separated_and_mixed_gaps(self):
        absent = unavailable("measurements_unavailable")
        failed = unavailable("helper_execution_failed")
        report = summarize(absent, failed, snapshot(), absent)
        self.assertEqual(report["missing_evidence"], {
            "reason_counts": {"measurements_unavailable": 2, "helper_execution_failed": 1},
            "gaps": [{"first_sample": 1, "last_sample": 2}, {"first_sample": 4, "last_sample": 4}],
        })

    def test_extremes(self):
        self.assertEqual(summarize(snapshot(), snapshot())["missing_evidence"],
                         {"reason_counts": {}, "gaps": []})
        missing = unavailable("measurements_unavailable")
        self.assertEqual(summarize(missing, missing)["missing_evidence"]["gaps"],
                         [{"first_sample": 1, "last_sample": 2}])
