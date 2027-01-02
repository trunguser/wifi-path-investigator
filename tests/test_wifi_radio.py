import io
import json
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from contextlib import redirect_stdout
from unittest.mock import Mock, patch

from wifi_radio import (
    MAX_HELPER_OUTPUT_BYTES,
    collect_snapshot,
    compile_bounded_helper,
    compiled_snapshot_collector,
    decode_helper_result,
    main,
    run_bounded_helper,
    unavailable,
    validate_public_snapshot,
    validate_snapshot,
)


def raw_snapshot(**changes):
    value = {
        "schemaVersion": 1,
        "platform": "macOS CoreWLAN",
        "interfacePowerOn": True,
        "available": True,
        "rssiDbm": -58,
        "noiseDbm": -92,
        "snrDb": 34,
        "channel": 44,
        "transmitRateMbps": 720.0,
    }
    value.update(changes)
    return value


class Result:
    def __init__(self, returncode=0, stdout=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = ""


class WifiRadioTests(unittest.TestCase):
    @staticmethod
    def decoding_failure(_command, **_options):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    def test_valid_snapshot_keeps_only_non_identifying_measurements(self):
        snapshot = validate_snapshot(raw_snapshot())
        self.assertTrue(snapshot["available"])
        self.assertIsNone(snapshot["reason_code"])
        self.assertEqual(snapshot["measurements"]["snr_db"], 34)
        self.assertEqual(
            set(snapshot["measurements"]),
            {"rssi_dbm", "noise_dbm", "snr_db", "channel", "transmit_rate_mbps"},
        )

    def test_unknown_unavailability_reason_code_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Unsupported unavailability reason"):
            unavailable("invented_state")

    def test_unavailable_reason_is_canonical_for_its_code(self):
        snapshot = unavailable("helper_execution_failed")

        snapshot["reason"] = "private-marker"
        with self.assertRaises(ValueError):
            validate_public_snapshot(snapshot)

    def test_cli_rejects_collector_schema_drift(self):
        snapshot = {**unavailable("measurements_unavailable"), "ssid": "private-marker"}
        output = io.StringIO()

        with redirect_stdout(output):
            main(collector=lambda: snapshot)

        report = json.loads(output.getvalue())
        self.assertEqual(report["reason_code"], "helper_invalid_output")
        self.assertNotIn("private-marker", output.getvalue())

    def test_cli_contains_unexpected_collector_exception(self):
        output = io.StringIO()

        def fail():
            raise RuntimeError("private-marker")

        with redirect_stdout(output):
            main(collector=fail)

        report = json.loads(output.getvalue())
        self.assertEqual(report["reason_code"], "collector_internal_failure")
        self.assertNotIn("private-marker", output.getvalue())

    def test_inconsistent_snr_is_rejected(self):
        with self.assertRaises(ValueError):
            validate_snapshot(raw_snapshot(snrDb=99))

    @unittest.skipUnless(sys.platform == "darwin", "requires Swift and CoreWLAN")
    def test_swift_missing_interface_preserves_unavailable_reason(self):
        helper = Path(__file__).resolve().parents[1] / "macos_wifi_snapshot.swift"
        source = helper.read_text(encoding="utf-8")
        lookup = "CWWiFiClient.shared().interface()"
        self.assertEqual(source.count(lookup), 1)
        # Run the real serializer with no interface, regardless of host radio state.
        result = subprocess.run(
            ["xcrun", "swift", "-"],
            input=source.replace(lookup, "Optional<CWInterface>.none"),
            text=True, capture_output=True, timeout=60, check=True,
        )
        self.assertEqual(decode_helper_result(result), unavailable("measurements_unavailable"))

    def test_unavailable_snapshot_is_not_coerced_to_zero(self):
        snapshot = validate_snapshot(raw_snapshot(available=False, rssiDbm=None, noiseDbm=None, snrDb=None, channel=None, transmitRateMbps=None))
        self.assertFalse(snapshot["available"])
        self.assertIsNone(snapshot["measurements"])

    def test_unavailable_snapshot_cannot_hide_measurements(self):
        with self.assertRaises(ValueError):
            validate_snapshot(raw_snapshot(available=False))

    def test_available_snapshot_requires_powered_interface(self):
        with self.assertRaises(ValueError):
            validate_snapshot(raw_snapshot(interfacePowerOn=False))

    def test_non_macos_is_explicitly_unsupported(self):
        snapshot = collect_snapshot(system="Linux")
        self.assertFalse(snapshot["available"])
        self.assertEqual(snapshot["reason_code"], "unsupported_platform")
        self.assertIn("macOS", snapshot["reason"])

    def test_runner_receives_fixed_helper_command(self):
        def runner(command, **options):
            self.assertEqual(command[:2], ["xcrun", "swift"])
            self.assertTrue(command[2].endswith("macos_wifi_snapshot.swift"))
            self.assertEqual(options["timeout"], 20)
            return Result(stdout=json.dumps(raw_snapshot()))

        snapshot = collect_snapshot(runner=runner, system="Darwin")
        self.assertEqual(snapshot["measurements"]["rssi_dbm"], -58)

    def test_default_runner_accepts_bounded_output(self):
        document = json.dumps(raw_snapshot())
        padding = MAX_HELPER_OUTPUT_BYTES - len(document.encode("utf-8"))
        command = [
            sys.executable,
            "-c",
            f"import sys; sys.stdout.write({document + ' ' * padding!r})",
        ]

        snapshot = run_bounded_helper(command, 2)

        self.assertTrue(snapshot["available"])

    def test_default_runner_stops_oversized_output_before_helper_exit(self):
        command = [
            sys.executable,
            "-c",
            "import sys,time; "
            f"sys.stdout.buffer.write(b'x' * {MAX_HELPER_OUTPUT_BYTES + 1}); "
            "sys.stdout.flush(); time.sleep(2)",
        ]

        snapshot = run_bounded_helper(command, 1)

        self.assertFalse(snapshot["available"])
        self.assertEqual(snapshot["reason_code"], "helper_invalid_output")
        self.assertIn("unsupported result", snapshot["reason"])

    def test_default_runner_preserves_execution_timeout(self):
        command = [
            sys.executable,
            "-c",
            "import time; time.sleep(2)",
        ]

        snapshot = run_bounded_helper(command, 0.1)

        self.assertFalse(snapshot["available"])
        self.assertEqual(snapshot["reason_code"], "helper_execution_failed")

    def test_timeout_terminates_helper_descendants(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "descendant-survived"
            child = (
                "import pathlib,time; time.sleep(0.4); "
                f"pathlib.Path({str(marker)!r}).write_text('survived')"
            )
            parent = (
                "import subprocess,sys,time; "
                f"subprocess.Popen([sys.executable, '-c', {child!r}]); "
                "time.sleep(2)"
            )

            snapshot = run_bounded_helper(
                [sys.executable, "-c", parent],
                0.1,
            )
            time.sleep(0.5)

            self.assertEqual(
                snapshot["reason_code"],
                "helper_execution_failed",
            )
            self.assertFalse(marker.exists())

    def test_timeout_terminates_descendant_after_parent_exits(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "descendant-survived"
            child = (
                "import pathlib,time; time.sleep(0.4); "
                f"pathlib.Path({str(marker)!r}).write_text('survived')"
            )
            parent = (
                "import subprocess,sys; "
                f"subprocess.Popen([sys.executable, '-c', {child!r}])"
            )

            snapshot = run_bounded_helper([sys.executable, "-c", parent], 0.15)
            time.sleep(0.5)

            self.assertEqual(snapshot["reason_code"], "helper_execution_failed")
            self.assertFalse(marker.exists())

    def test_output_limit_terminates_helper_descendants(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "descendant-survived"
            child = (
                "import pathlib,time; time.sleep(0.4); "
                f"pathlib.Path({str(marker)!r}).write_text('survived')"
            )
            parent = (
                "import subprocess,sys,time; "
                f"subprocess.Popen([sys.executable, '-c', {child!r}]); "
                f"sys.stdout.buffer.write(b'x' * {MAX_HELPER_OUTPUT_BYTES + 1}); "
                "sys.stdout.flush(); time.sleep(2)"
            )

            snapshot = run_bounded_helper(
                [sys.executable, "-c", parent],
                1,
            )
            time.sleep(0.5)

            self.assertEqual(snapshot["reason_code"], "helper_invalid_output")
            self.assertFalse(marker.exists())

    def test_helper_failure_returns_unavailable_without_stderr(self):
        def runner(command, **options):
            return Result(returncode=1, stdout="")

        snapshot = collect_snapshot(runner=runner, system="Darwin")
        self.assertFalse(snapshot["available"])
        self.assertEqual(snapshot["reason_code"], "helper_nonzero_exit")
        self.assertNotIn("stderr", snapshot)

    def test_helper_decode_failure_is_not_execution_failure(self):
        snapshot = collect_snapshot(runner=self.decoding_failure, system="Darwin")

        self.assertFalse(snapshot["available"])
        self.assertIn("unsupported result", snapshot["reason"])

    def test_default_runner_invalid_utf8_is_unsupported_output(self):
        command = [
            sys.executable,
            "-c",
            "import sys; sys.stdout.buffer.write(b'\\xff')",
        ]

        snapshot = run_bounded_helper(command, 2)

        self.assertFalse(snapshot["available"])
        self.assertIn("unsupported result", snapshot["reason"])
        self.assertNotIn("could not run", snapshot["reason"])

    def test_helper_rejects_duplicate_json_keys(self):
        document = json.dumps(raw_snapshot()).replace(
            '"schemaVersion": 1',
            '"schemaVersion": 1, "schemaVersion": 1',
        )

        snapshot = decode_helper_result(Result(stdout=document))

        self.assertFalse(snapshot["available"])
        self.assertIn("unsupported result", snapshot["reason"])

    def test_helper_output_byte_limit_is_exact(self):
        document = json.dumps(raw_snapshot())
        padding = MAX_HELPER_OUTPUT_BYTES - len(document.encode("utf-8"))
        accepted = decode_helper_result(Result(stdout=document + " " * padding))
        rejected = decode_helper_result(Result(stdout=document + " " * (padding + 1)))

        self.assertTrue(accepted["available"])
        self.assertFalse(rejected["available"])
        self.assertIn("unsupported result", rejected["reason"])

    def test_compiled_collector_compiles_once_for_multiple_snapshots(self):
        commands = []

        def runner(command, **options):
            commands.append(command)
            if command[:2] == ["xcrun", "swiftc"]:
                self.assertEqual(options["timeout"], 30)
                return Result()
            self.assertEqual(options["timeout"], 20)
            return Result(stdout=json.dumps(raw_snapshot()))

        with compiled_snapshot_collector(runner=runner, system="Darwin") as collector:
            first = collector()
            second = collector()

        self.assertTrue(first["available"])
        self.assertTrue(second["available"])
        self.assertEqual(sum(command[:2] == ["xcrun", "swiftc"] for command in commands), 1)
        self.assertEqual(len(commands), 3)
        self.assertEqual(commands[1], commands[2])

    def test_compile_timeout_terminates_descendant(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "compiler-descendant-survived"
            child = (
                "import pathlib,time; time.sleep(0.4); "
                f"pathlib.Path({str(marker)!r}).write_text('survived')"
            )
            parent = (
                "import subprocess,sys,time; "
                f"subprocess.Popen([sys.executable, '-c', {child!r}]); "
                "time.sleep(2)"
            )

            result = compile_bounded_helper([sys.executable, "-c", parent], 0.15)
            time.sleep(0.5)

            self.assertIsNone(result)
            self.assertFalse(marker.exists())

    def test_compile_wait_error_still_stops_process_group(self):
        process = Mock(pid=48321)
        process.wait.side_effect = (OSError("wait failed"), 0)

        with patch("wifi_radio.subprocess.Popen", return_value=process):
            with patch("wifi_radio.os.killpg") as kill_group:
                result = compile_bounded_helper(["fixed-compiler"], 1)

        self.assertIsNone(result)
        kill_group.assert_called_once_with(48321, signal.SIGKILL)
        self.assertEqual(process.wait.call_count, 2)

    def test_compile_failure_keeps_every_snapshot_unavailable(self):
        commands = []

        def runner(command, **options):
            commands.append(command)
            return Result(returncode=1)

        with compiled_snapshot_collector(runner=runner, system="Darwin") as collector:
            first = collector()
            second = collector()

        self.assertFalse(first["available"])
        self.assertFalse(second["available"])
        self.assertEqual(first["reason_code"], "helper_compile_failed")
        self.assertIn("compiled", first["reason"])
        self.assertEqual(len(commands), 1)

    def test_compile_decode_failure_keeps_collector_unavailable(self):
        with compiled_snapshot_collector(
            runner=self.decoding_failure,
            system="Darwin",
        ) as collector:
            snapshot = collector()

        self.assertFalse(snapshot["available"])
        self.assertIn("compiled", snapshot["reason"])

    def test_non_macos_compiled_collector_never_invokes_runner(self):
        def runner(command, **options):
            self.fail("runner must not be called")

        with compiled_snapshot_collector(runner=runner, system="Linux") as collector:
            snapshot = collector()

        self.assertFalse(snapshot["available"])


if __name__ == "__main__":
    unittest.main()

