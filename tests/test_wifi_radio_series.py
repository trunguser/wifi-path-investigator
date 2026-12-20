import unittest

from wifi_radio_series import collect_series


def snapshot(rssi=-58, noise=-92, channel=44, rate=720.0):
    return {
        "available": True,
        "reason_code": None,
        "reason": None,
        "measurements": {
            "rssi_dbm": rssi,
            "noise_dbm": noise,
            "snr_db": rssi - noise,
            "channel": channel,
            "transmit_rate_mbps": rate,
        },
    }


class WifiRadioSeriesTests(unittest.TestCase):
    def test_summarizes_available_observations_without_average(self):
        values = iter((snapshot(-60, -90, 44, 600.0), snapshot(-50, -90, 44, 800.0), snapshot(-55, -90, 149, 700.0)))
        report = collect_series(
            3,
            0,
            collector=lambda: next(values),
            sleeper=lambda _: None,
            monotonic=lambda: 10.0,
        )
        self.assertEqual(report["summaries"]["rssi_dbm"], {"sample_count": 3, "median": -55, "minimum": -60, "maximum": -50})
        self.assertEqual(report["channel_distribution"], {"44": 2, "149": 1})
        self.assertNotIn("average", report["summaries"]["rssi_dbm"])

    def test_unavailable_observation_is_not_timing_or_radio_data(self):
        values = iter((snapshot(), {"available": False, "reason_code": "helper_execution_failed", "reason": "unavailable", "measurements": None}))
        report = collect_series(2, 0, collector=lambda: next(values), sleeper=lambda _: None)
        self.assertEqual(report["available_count"], 1)
        self.assertEqual(report["unavailable_count"], 1)
        self.assertEqual(report["observations"][1]["reason_code"], "helper_execution_failed")
        self.assertEqual(report["summaries"]["rssi_dbm"]["sample_count"], 1)

    def test_all_unavailable_series_has_no_synthetic_summary(self):
        unavailable = {"available": False, "reason_code": "measurements_unavailable", "reason": "unavailable", "measurements": None}
        report = collect_series(2, 0, collector=lambda: unavailable, sleeper=lambda _: None)
        self.assertEqual(report["available_count"], 0)
        self.assertEqual(report["channel_distribution"], {})
        self.assertEqual(
            report["summaries"]["rssi_dbm"],
            {"sample_count": 0, "median": None, "minimum": None, "maximum": None},
        )

    def test_waits_only_between_samples(self):
        waits = []
        collect_series(3, 1.5, collector=snapshot, sleeper=waits.append)
        self.assertEqual(waits, [1.5, 1.5])

    def test_rejects_unbounded_parameters(self):
        for samples, interval in ((1, 1), (11, 1), (2, -1), (2, 11), (True, 1)):
            with self.subTest(samples=samples, interval=interval):
                with self.assertRaises(ValueError):
                    collect_series(samples, interval)


if __name__ == "__main__":
    unittest.main()
