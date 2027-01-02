import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from wifi_radio import PRIVACY_NOTICE, unavailable
from wifi_radio_series import collect_series, main


def snapshot(rssi=-58, noise=-92, channel=44, rate=720.0):
    return {
        "schema_version": 1,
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
        "privacy": PRIVACY_NOTICE,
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
        values = iter((snapshot(), unavailable("helper_execution_failed")))
        report = collect_series(2, 0, collector=lambda: next(values), sleeper=lambda _: None)
        self.assertEqual(report["available_count"], 1)
        self.assertEqual(report["unavailable_count"], 1)
        self.assertEqual(report["observations"][1]["reason_code"], "helper_execution_failed")
        self.assertEqual(report["summaries"]["rssi_dbm"]["sample_count"], 1)

    def test_all_unavailable_series_has_no_synthetic_summary(self):
        unavailable_snapshot = unavailable("measurements_unavailable")
        report = collect_series(2, 0, collector=lambda: unavailable_snapshot, sleeper=lambda _: None)
        self.assertEqual(report["available_count"], 0)
        self.assertEqual(report["channel_distribution"], {})
        self.assertEqual(
            report["summaries"]["rssi_dbm"],
            {"sample_count": 0, "median": None, "minimum": None, "maximum": None},
        )

    def test_collector_exception_is_an_unavailable_observation(self):
        calls = 0

        def collector():
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("private-marker")
            return snapshot(rssi=-50 - calls)

        report = collect_series(3, 0, collector=collector, sleeper=lambda _: None)

        self.assertEqual(report["sample_count"], 3)
        self.assertEqual(report["available_count"], 2)
        self.assertEqual(report["unavailable_count"], 1)
        self.assertEqual(
            report["observations"][1]["reason_code"],
            "collector_internal_failure",
        )
        self.assertNotIn("private-marker", str(report))
        self.assertEqual(report["summaries"]["rssi_dbm"]["sample_count"], 2)

    def test_waits_only_between_samples(self):
        waits = []
        collect_series(3, 1.5, collector=snapshot, sleeper=waits.append)
        self.assertEqual(waits, [1.5, 1.5])

    def test_rejects_invalid_collector_evidence_before_summary(self):
        for field, value in (("snr_db", 999), ("ssid", "private-marker")):
            with self.subTest(field=field):
                invalid = snapshot()
                if field == "ssid":
                    invalid[field] = value
                else:
                    invalid["measurements"][field] = value
                with self.assertRaises(ValueError):
                    collect_series(2, 0, collector=lambda: invalid, sleeper=lambda _: None)

    def test_rejects_unbounded_parameters(self):
        for samples, interval in ((1, 1), (11, 1), (2, -1), (2, 11), (True, 1)):
            with self.subTest(samples=samples, interval=interval):
                with self.assertRaises(ValueError):
                    collect_series(samples, interval)

    def test_series_cli_handles_unavailable_build_directory(self):
        output = io.StringIO()
        with (
            patch("wifi_radio.platform.system", return_value="Darwin"),
            patch("wifi_radio.tempfile.TemporaryDirectory", side_effect=OSError("private-marker")),
            patch("wifi_radio.compile_bounded_helper") as compile_helper,
            redirect_stdout(output),
        ):
            main(["--samples", "2", "--interval", "0"])
        compile_helper.assert_not_called()
        report = json.loads(output.getvalue())
        self.assertEqual(report["unavailable_count"], 2)
        self.assertEqual(report["available_count"], 0)
        for observation in report["observations"]:
            self.assertEqual(observation["reason_code"], "helper_compile_failed")
            self.assertIsNone(observation["measurements"])
        self.assertNotIn("private-marker", output.getvalue())

    def test_invalid_cli_parameters_do_not_compile_helper(self):
        with patch("wifi_radio_series.compiled_snapshot_collector") as compiler:
            for options in (("--samples", "1"), ("--interval", "-1"), ("--interval", "nan")):
                with self.subTest(options=options):
                    with redirect_stderr(io.StringIO()):
                        with self.assertRaises(SystemExit) as raised:
                            main(list(options))
                    self.assertEqual(raised.exception.code, 2)
        compiler.assert_not_called()


if __name__ == "__main__":
    unittest.main()
