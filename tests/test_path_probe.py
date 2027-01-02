import argparse
import io
import json
import socket
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import MagicMock, patch

from path_probe import assessment, endpoint, main, probe, summarize, validate_parameters


class PathProbeTests(unittest.TestCase):
    def test_cli_keeps_report_when_hostname_encoding_fails(self):
        invalid_host = "a" * 64 + ".localhost"
        # Exercise Python's hostname encoding without allowing DNS lookups.
        resolve = socket.getaddrinfo

        def local_resolver(host, port, **kwargs):
            return resolve(host, port, flags=socket.AI_NUMERICHOST, **kwargs)

        output = io.StringIO()
        with socket.socket() as listener, patch("socket.getaddrinfo", local_resolver):
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            with redirect_stdout(output):
                main(["--local", f"127.0.0.1:{listener.getsockname()[1]}",
                      "--remote", f"{invalid_host}:8765", "--samples", "1"])

        report = json.loads(output.getvalue())
        self.assertEqual(report["local"]["outcomes"]["connected"], 1)
        self.assertEqual(report["remote"]["outcomes"]["dns_error"], 1)
        self.assertIsNone(report["remote"]["median_resolved_dns_ms"])
        self.assertIsNone(report["remote"]["median_successful_connect_ms"])
        self.assertNotIn(invalid_host, output.getvalue())
        self.assertIn("remote address resolution failed", report["assessment"])
        self.assertIn("TCP was not attempted", report["assessment"])
        self.assertNotIn("did not respond", report["assessment"])

    def test_resolution_assessment_preserves_reference_priority(self):
        mixed = {"outcomes": {"connected": 1, "dns_error": 1, "timeout": 1}}
        failed = {"outcomes": {"connected": 0, "dns_error": 3}}
        result = assessment(mixed, failed)
        self.assertIn("local reference address resolution failed", result)
        self.assertIn("1 of 3", result)
        self.assertIn("TCP was not attempted for those samples", result)
        self.assertNotIn("remote", result)

    def test_multi_address_failure_does_not_depend_on_resolver_order(self):
        addresses = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", (host, 8765))
            for host in ("127.0.0.1", "127.0.0.2")
        ]
        for errors, expected in (
            ((socket.timeout(), ConnectionRefusedError()), "timeout"),
            ((ConnectionRefusedError(), socket.timeout()), "timeout"),
            ((OSError(), ConnectionRefusedError()), "connect_error"),
            ((ConnectionRefusedError(), ConnectionRefusedError()), "refused"),
            ((socket.timeout(), None), "connected"),
        ):
            with self.subTest(errors=tuple(type(error).__name__ for error in errors)):
                connections = []
                for error in errors:
                    connection = MagicMock()
                    connection.__enter__.return_value.connect.side_effect = error
                    connections.append(connection)
                with (
                    patch("path_probe.socket.getaddrinfo", return_value=addresses),
                    patch("path_probe.socket.socket", side_effect=connections),
                ):
                    result = probe("127.0.0.1", 8765, 1)
                self.assertEqual(result["outcome"], expected)
                self.assertIsNotNone(result["connect_ms"])
                if expected != "connected":
                    self.assertIsNone(summarize([result])["median_successful_connect_ms"])

    def test_cli_timeout_summary_describes_samples_not_each_address(self):
        addresses = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", (host, 8765))
            for host in ("127.0.0.1", "127.0.0.2")
        ]
        for first, second in (
            (socket.timeout, ConnectionRefusedError),
            (ConnectionRefusedError, socket.timeout),
        ):
            with self.subTest(first=first.__name__):
                output = io.StringIO()
                with (
                    patch("path_probe.socket.getaddrinfo", return_value=addresses),
                    patch("path_probe.socket.socket") as factory,
                    patch("path_probe.time.monotonic", return_value=0),
                    redirect_stdout(output),
                ):
                    connect = factory.return_value.__enter__.return_value.connect
                    # The reference connects immediately. Both comparison addresses fail.
                    connect.side_effect = [None, first(), second()]
                    main(["--local", "127.0.0.1:8765", "--remote", "localhost:8765", "--samples", "1"])
                self.assertEqual(connect.call_count, 3)
                report = json.loads(output.getvalue())
                self.assertEqual(report["remote"]["outcomes"]["timeout"], 1)
                self.assertEqual(report["remote"]["outcomes"]["refused"], 0)
                self.assertIsNone(report["remote"]["median_successful_connect_ms"])
                self.assertIn("sample", report["assessment"])
                self.assertNotIn("Every TCP connection attempt", report["assessment"])
                self.assertIn("cause is unknown", report["assessment"])

    def test_open_and_closed_loopback_port(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            port = listener.getsockname()[1]
            worker = threading.Thread(target=lambda: listener.accept()[0].close())
            worker.start()
            open_result = probe("127.0.0.1", port, 1)
            worker.join(timeout=2)
        closed_result = probe("127.0.0.1", port, 1)
        self.assertEqual(open_result["outcome"], "connected")
        self.assertEqual(closed_result["outcome"], "refused")

    def test_summary_does_not_turn_failure_into_latency(self):
        result = summarize([{"outcome": "refused", "dns_ms": 2, "connect_ms": 1}, {"outcome": "timeout", "dns_ms": 4, "connect_ms": 1000}])
        self.assertIsNone(result["median_successful_connect_ms"])
        self.assertEqual(result["median_resolved_dns_ms"], 3)
        self.assertEqual(result["outcomes"]["refused"], 1)

    def test_cli_distinguishes_repeated_refusal_from_timeout(self):
        success = {"outcome": "connected", "dns_ms": 1, "connect_ms": 1}
        for outcome, expected in (("refused", "refused"), ("timeout", "timed out")):
            failure = dict(success, outcome=outcome)
            for reference in (True, False):
                with self.subTest(outcome=outcome, reference=reference):
                    pair = [failure, success] if reference else [success, failure]
                    output = io.StringIO()
                    with patch("path_probe.probe", side_effect=pair * 2), redirect_stdout(output):
                        main(["--local", "127.0.0.1:8765", "--remote", "127.0.0.1:8766", "--samples", "2"])
                    message = json.loads(output.getvalue())["assessment"]
                    self.assertIn("local reference" if reference else "remote", message)
                    self.assertIn(expected, message)
                    self.assertNotIn("respond", message)
                    self.assertNotIn("inconsistent", message)
                    if outcome == "timeout":
                        self.assertIn("cause is unknown", message)

    def test_no_wifi_conclusion_from_tcp_success(self):
        successful = {"outcomes": {"connected": 1}}
        result = assessment(successful, successful)
        self.assertIn("Wi-Fi quality was not measured", result)
        self.assertIn("Application responses were not tested", result)

    def test_partial_reference_success_is_reported_as_inconsistent(self):
        partial = {"outcomes": {"connected": 1, "refused": 1}}
        healthy = {"outcomes": {"connected": 2, "refused": 0}}
        result = assessment(partial, healthy)
        self.assertIn("local reference target succeeded in 1 of 2 samples", result)
        self.assertNotIn("Both configured TCP services responded", result)

    def test_partial_comparison_success_is_reported_as_inconsistent(self):
        healthy = {"outcomes": {"connected": 2, "refused": 0}}
        partial = {"outcomes": {"connected": 1, "refused": 1}}
        result = assessment(healthy, partial)
        self.assertIn("remote target succeeded in 1 of 2 samples", result)
        self.assertNotIn("Both configured TCP services responded", result)

    def test_cli_report_keeps_partial_reference_failure_visible(self):
        connected = {"outcome": "connected", "dns_ms": 1, "connect_ms": 1}
        refused = {"outcome": "refused", "dns_ms": 1, "connect_ms": 1}
        output = io.StringIO()
        with patch("path_probe.probe", side_effect=[connected, connected, refused, connected]):
            with redirect_stdout(output):
                main(["--local", "127.0.0.1:8765", "--remote", "127.0.0.1:8766", "--samples", "2"])
        report = json.loads(output.getvalue())
        self.assertEqual(report["local"]["outcomes"]["connected"], 1)
        self.assertIn("local reference target succeeded in 1 of 2 samples", report["assessment"])

    def test_endpoint_validation(self):
        self.assertEqual(endpoint("127.0.0.1:8080"), ("127.0.0.1", 8080))
        with self.assertRaises(Exception):
            endpoint("127.0.0.1:0")

    def test_bracketed_ipv6_loopback_connects(self):
        try:
            listener = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
            listener.bind(("::1", 0))
        except OSError:
            self.skipTest("IPv6 loopback is unavailable")
        with listener:
            listener.listen(1)
            port = listener.getsockname()[1]
            result = probe(*endpoint(f"[::1]:{port}"), 1)
        self.assertEqual(result["outcome"], "connected")

    def test_endpoint_rejects_oversized_port_without_traceback(self):
        with self.assertRaises(Exception) as raised:
            endpoint("127.0.0.1:" + "9" * 5000)
        self.assertIsInstance(raised.exception, argparse.ArgumentTypeError)

    def test_endpoint_rejects_malformed_ipv6_brackets(self):
        for value in ("[::1:8765", "::1]:8765", "[localhost]:8765", "[]:8765"):
            with self.subTest(value=value), self.assertRaises(argparse.ArgumentTypeError):
                endpoint(value)

    def test_cli_rejects_aggregate_connect_wait_before_probing(self):
        with patch("path_probe.probe") as socket_probe:
            with redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    main(["--local", "127.0.0.1:8765", "--remote", "127.0.0.1:8766", "--samples", "4", "--timeout", "10"])

        self.assertEqual(raised.exception.code, 2)
        socket_probe.assert_not_called()

    def test_exact_configured_connect_wait_limit_is_allowed(self):
        validate_parameters(3, 10)
        with self.assertRaises(ValueError):
            validate_parameters(4, 10)


if __name__ == "__main__":
    unittest.main()
