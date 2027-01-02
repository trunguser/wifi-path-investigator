import unittest

from offline_loopback import render


def fixture():
    counts = dict(connected=1, refused=0, timeout=0, dns_error=0, connect_error=0)
    return {
        "scope": "loopback TCP services only", "schema_version": 2,
        "samples_per_service": 1, "run_id": "private-marker",
        "local": {"outcomes": counts, "median_successful_connect_ms": 0},
        "remote": {"outcomes": dict(counts, connected=0, dns_error=1)},
    }


class ViewerTests(unittest.TestCase):
    def test_timing_states_and_projection(self):
        text = render(fixture())
        self.assertIn("eligible): 0 ms", text)
        self.assertIn("eligible): missing", text)
        self.assertIn("eligible): no qualifying samples", text)
        self.assertNotIn("private-marker", text)

    def test_inconsistent_report(self):
        for change in ({"samples_per_service": 2}, {"schema_version": True}, {"scope": "other"}):
            with self.assertRaises(ValueError):
                render(dict(fixture(), **change))
        report = fixture()
        report["remote"]["median_successful_connect_ms"] = 10
        with self.assertRaises(ValueError):
            render(report)
