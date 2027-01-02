import http.client
from copy import deepcopy
import json
import os
import socket
import subprocess
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import Mock, patch

from web_app import MAX_REQUEST_HEADER_BYTES, create_server, strict_json_loads
from wifi_radio import PRIVACY_NOTICE, unavailable


class WebAppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = create_server(0)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    def setUp(self):
        self.server.latest_run_report = None
        self.server.latest_run_id = None
        self.server.run_generation += 1

    def request(self, path, data=None, headers=None):
        request = urllib.request.Request(self.base + path, data=data, headers=headers or {})
        try:
            with urllib.request.urlopen(request, timeout=3) as response:
                return response.status, response.read(), response.headers
        except urllib.error.HTTPError as response:
            with response:
                return response.code, response.read(), response.headers

    def raw_post(self, path, body, headers):
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.server.server_port, timeout=3
        )
        try:
            connection.putrequest("POST", path, skip_host=True)
            for name, value in headers:
                connection.putheader(name, value)
            connection.endheaders(body)
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def assistant_request_after_previous_response(self, payload):
        for _ in range(20):
            response = self.request("/api/assistant", payload, {"Content-Type": "application/json"})
            if response[0] != 429:
                return response
            time.sleep(0.01)
        self.fail("Assistant did not release its request lock")

    def test_static_page_and_security_headers(self):
        status, body, headers = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn(b"Loopback Lab", body)
        self.assertIn(b'assistant-summary', body)
        self.assertEqual(headers["X-Frame-Options"], "DENY")
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertIsNone(headers["Server"])
        for asset in ("/app.js", "/style.css"):
            asset_status, asset_body, _ = self.request(asset)
            self.assertEqual(asset_status, 200)
            self.assertTrue(asset_body)

    def test_console_discloses_optional_measurements_and_sharing(self):
        status, body, _ = self.request("/")
        self.assertEqual(status, 200)
        scope = body.split(b'class="scope">', 1)[1].split(b"</div>", 1)[0]
        self.assertNotIn(b"no cloud upload", scope)
        self.assertNotIn(b"no Wi-Fi radio measurement", scope)
        self.assertIn(b"optional macOS radio snapshot", scope)
        self.assertIn(b"Gemini", scope)
        consent = body.split(b'id="gemini-consent"', 1)[1].split(b"</label>", 1)[0]
        for field in (b"lab scope", b"sample count", b"outcome counts"):
            self.assertIn(field, consent)

    def test_client_disconnect_during_response_is_contained(self):
        handler = object.__new__(self.server.RequestHandlerClass)
        handler.send_response = Mock()
        handler.send_header = Mock()

        failures = (
            (ConnectionResetError("headers disconnected"), None),
            (None, BrokenPipeError("body disconnected")),
        )
        for header_error, body_error in failures:
            with self.subTest(stage="headers" if header_error else "body"):
                handler.close_connection = False
                handler.end_headers = Mock(side_effect=header_error)
                handler.wfile = Mock()
                handler.wfile.write.side_effect = body_error

                handler.respond(200, b"{}")

                self.assertTrue(handler.close_connection)

        handler.end_headers = Mock(side_effect=RuntimeError("implementation error"))
        handler.wfile = Mock()
        with self.assertRaisesRegex(RuntimeError, "implementation error"):
            handler.respond(200, b"{}")

    def test_unsupported_method_uses_bounded_json_error(self):
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.server.server_port, timeout=3
        )
        try:
            connection.request("TRACE", "/api/runs")
            response = connection.getresponse()
            body = response.read()
            self.assertEqual(response.status, 405)
            self.assertEqual(response.headers["Allow"], "GET, POST")
            self.assertEqual(response.headers["Content-Type"], "application/json; charset=utf-8")
            self.assertEqual(response.headers["X-Frame-Options"], "DENY")
            self.assertIsNone(response.headers["Server"])
            self.assertEqual(json.loads(body), {"error": "Method not allowed"})
        finally:
            connection.close()

    def test_only_expected_assets(self):
        status, _, _ = self.request("/../path_probe.py")
        self.assertEqual(status, 404)

    def test_same_port_is_one_loopback_target(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(4)
            port = listener.getsockname()[1]
            payload = json.dumps({"local_port": port, "remote_port": port, "samples": 2}).encode()
            status, body, _ = self.request("/api/runs", payload, {"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        report = json.loads(body)
        self.assertEqual(report["local"]["outcomes"]["connected"], 2)
        self.assertEqual(report["remote"]["outcomes"]["connected"], 2)
        self.assertNotIn("127.0.0.1", body.decode())
        self.assertIn("did not exercise a Wi-Fi link", report["assessment"])
        self.assertIn("same loopback port", report["assessment"])
        self.assertNotIn("Both loopback services", report["assessment"])
        self.assertNotIn("local_port", report)
        self.assertNotIn("remote_port", report)

    def test_same_port_preserves_different_sample_outcomes(self):
        success = {"outcome": "connected", "dns_ms": 0, "connect_ms": 1}
        refused = dict(success, outcome="refused")
        payload = json.dumps({"local_port": 8765, "remote_port": 8765, "samples": 1}).encode()
        with patch("web_app.probe", side_effect=[success, refused]):
            status, body, _ = self.request("/api/runs", payload, {"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        report = json.loads(body)
        self.assertIn("same loopback port", report["assessment"])
        self.assertEqual(report["local"]["outcomes"]["connected"], 1)
        self.assertEqual(report["remote"]["outcomes"]["refused"], 1)

    def test_probe_failure_is_contained_and_releases_run_lock(self):
        payload = json.dumps(
            {"local_port": 8765, "remote_port": 8766, "samples": 1}
        ).encode()
        headers = {"Content-Type": "application/json"}
        with patch("web_app.probe", side_effect=RuntimeError("private-marker")):
            status, body, _ = self.request("/api/runs", payload, headers)
        self.assertEqual(status, 503)
        self.assertEqual(
            json.loads(body), {"error": "Diagnostic evidence is unavailable"}
        )
        self.assertNotIn(b"private-marker", body)

        observation = {"outcome": "connected", "dns_ms": 0.1, "connect_ms": 0.2}
        with patch("web_app.probe", return_value=observation):
            status, body, _ = self.request("/api/runs", payload, headers)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["local"]["outcomes"]["connected"], 1)

    def test_refused_port_interpretation(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(2)
            open_port = listener.getsockname()[1]
            with socket.socket() as unavailable:
                unavailable.bind(("127.0.0.1", 0))
                closed_port = unavailable.getsockname()[1]
            payload = json.dumps({"local_port": open_port, "remote_port": closed_port, "samples": 1}).encode()
            status, body, _ = self.request("/api/runs", payload, {"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        report = json.loads(body)
        self.assertEqual(report["remote"]["outcomes"]["refused"], 1)
        self.assertIn("not a Wi-Fi failure", report["assessment"])

    def test_rejects_arbitrary_target(self):
        payload = json.dumps({"local_port": 8765, "remote_port": 8766, "samples": 1, "host": "example.com"}).encode()
        status, _, _ = self.request("/api/runs", payload, {"Content-Type": "application/json"})
        self.assertEqual(status, 400)

    def test_rejects_duplicate_request_headers(self):
        body = b'{"local_port":8765,"remote_port":8766,"samples":1}'
        base = [
            ("Host", f"127.0.0.1:{self.server.server_port}"),
            ("Content-Type", "application/json"),
            ("Content-Length", str(len(body))),
        ]
        duplicates = {
            "host": [("Host", f"127.0.0.1:{self.server.server_port}")],
            "content-type": [("Content-Type", "application/json")],
            "content-length": [("Content-Length", str(len(body)))],
            "origin": [
                ("Origin", f"http://127.0.0.1:{self.server.server_port}"),
                ("Origin", f"http://127.0.0.1:{self.server.server_port}"),
            ],
        }
        for name, extra in duplicates.items():
            with self.subTest(header=name):
                status, response = self.raw_post(
                    "/api/runs", body, base + extra
                )
                self.assertEqual(status, 400)
                self.assertEqual(
                    json.loads(response)["error"],
                    "Ambiguous request",
                )

    def test_rejects_transfer_encoding_with_content_length(self):
        body = b'{"local_port":8765,"remote_port":8766,"samples":1}'
        headers = [
            ("Host", f"127.0.0.1:{self.server.server_port}"),
            ("Content-Type", "application/json"),
            ("Content-Length", str(len(body))),
            ("Transfer-Encoding", "chunked"),
        ]
        status, response = self.raw_post("/api/runs", body, headers)
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(response)["error"], "Ambiguous request")

    def test_rejects_non_decimal_content_length_syntax(self):
        body = b'{"local_port":8765,"remote_port":8766,"samples":1}'
        for value in (
            f"+{len(body)}",
            f"{len(body)},{len(body)}",
            "0x40",
            "1e2",
            "0" * 11,
        ):
            with self.subTest(value=value):
                headers = [
                    ("Host", f"127.0.0.1:{self.server.server_port}"),
                    ("Content-Type", "application/json"),
                    ("Content-Length", value),
                ]
                status, response = self.raw_post("/api/runs", body, headers)
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(response)["error"], "Invalid content length")

    def test_rejects_incomplete_request_body(self):
        body = b'{"local_port":8765}'
        request = (
            f"POST /api/runs HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.server.server_port}\r\n"
            "Content-Type: application/json\r\n"
            f"Content-Length: {len(body) + 5}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii") + body
        with socket.create_connection(("127.0.0.1", self.server.server_port), timeout=3) as client:
            client.sendall(request)
            client.shutdown(socket.SHUT_WR)
            response = b""
            while chunk := client.recv(4096):
                response += chunk
        status_line, _, response_body = response.partition(b"\r\n\r\n")
        self.assertIn(b" 400 ", status_line)
        self.assertEqual(json.loads(response_body)["error"], "Incomplete request body")

    def test_times_out_incomplete_request_headers(self):
        previous_timeout = self.server.request_header_timeout
        self.server.request_header_timeout = 0.05
        try:
            with socket.create_connection(
                ("127.0.0.1", self.server.server_port), timeout=1
            ) as client:
                client.settimeout(1)
                client.sendall(
                    b"POST /api/runs HTTP/1.1\r\nHost: 127.0.0.1"
                )
                try:
                    received = client.recv(1)
                except ConnectionResetError:
                    received = b""
        finally:
            self.server.request_header_timeout = previous_timeout

        self.assertEqual(received, b"")

    def test_header_deadline_is_absolute_during_slow_progress(self):
        previous_timeout = self.server.request_header_timeout
        self.server.request_header_timeout = 0.12
        try:
            with socket.create_connection(
                ("127.0.0.1", self.server.server_port), timeout=1
            ) as client:
                client.settimeout(1)
                client.sendall(b"POST /api/runs HTTP/1.1\r\n")
                for character in b"Host: 12":
                    try:
                        client.sendall(bytes((character,)))
                    except OSError:
                        break
                    time.sleep(0.03)
                try:
                    received = client.recv(1)
                except ConnectionResetError:
                    received = b""
        finally:
            self.server.request_header_timeout = previous_timeout

        self.assertEqual(received, b"")

    def test_rejects_headers_over_the_total_byte_budget(self):
        request = (
            f"POST /api/runs HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.server.server_port}\r\n"
            "X-Fill: "
        ).encode("ascii") + b"a" * MAX_REQUEST_HEADER_BYTES + b"\r\n\r\n"
        with socket.create_connection(
            ("127.0.0.1", self.server.server_port), timeout=2
        ) as client:
            client.sendall(request)
            response = b""
            while chunk := client.recv(4096):
                response += chunk

        response_headers, _, response_body = response.partition(b"\r\n\r\n")
        self.assertIn(b" 431 ", response_headers)
        self.assertIn(b"X-Frame-Options: DENY", response_headers)
        self.assertEqual(json.loads(response_body), {"error": "Invalid HTTP request"})

    def test_times_out_stalled_request_body(self):
        request = (
            f"POST /api/runs HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.server.server_port}\r\n"
            "Content-Type: application/json\r\n"
            "Content-Length: 64\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        original_timeout = getattr(self.server, "request_body_timeout", None)
        self.server.request_body_timeout = 0.05
        try:
            with socket.create_connection(
                ("127.0.0.1", self.server.server_port), timeout=1
            ) as client:
                client.sendall(request)
                response = b""
                while chunk := client.recv(4096):
                    response += chunk
        finally:
            if original_timeout is None:
                del self.server.request_body_timeout
            else:
                self.server.request_body_timeout = original_timeout
        status_line, _, response_body = response.partition(b"\r\n\r\n")
        self.assertIn(b" 408 ", status_line)
        self.assertEqual(json.loads(response_body)["error"], "Request body timed out")

    def test_request_body_deadline_is_absolute_during_slow_progress(self):
        request = (
            f"POST /api/runs HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.server.server_port}\r\n"
            "Content-Type: application/json\r\n"
            "Content-Length: 64\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        original_timeout = self.server.request_body_timeout
        self.server.request_body_timeout = 0.1
        stop_sending = threading.Event()
        try:
            with socket.create_connection(
                ("127.0.0.1", self.server.server_port), timeout=0.5
            ) as client:
                client.sendall(request)

                def send_slowly():
                    while not stop_sending.wait(0.02):
                        try:
                            client.sendall(b" ")
                        except OSError:
                            return

                sender = threading.Thread(target=send_slowly)
                sender.start()
                try:
                    response = b""
                    while chunk := client.recv(4096):
                        response += chunk
                finally:
                    stop_sending.set()
                    sender.join(timeout=1)
        finally:
            self.server.request_body_timeout = original_timeout

        status_line, _, response_body = response.partition(b"\r\n\r\n")
        self.assertIn(b" 408 ", status_line)
        self.assertEqual(json.loads(response_body)["error"], "Request body timed out")

    def test_rejects_duplicate_json_keys_and_constants(self):
        bodies = (
            b'{"local_port":8765,"remote_port":8766,"samples":1,"samples":2}',
            b'{"local_port":8765,"remote_port":8766,"samples":NaN}',
            b'{"local_port":8765,"remote_port":8766,"samples":Infinity}',
        )
        for body in bodies:
            with self.subTest(body=body):
                status, response, _ = self.request(
                    "/api/runs",
                    body,
                    {"Content-Type": "application/json"},
                )
                self.assertEqual(status, 400)
                self.assertEqual(json.loads(response)["error"], "Invalid JSON")

    def test_rejects_excessive_json_nesting_before_collection(self):
        body = ("[" * 65 + "0" + "]" * 65).encode()
        with patch("web_app.collect_snapshot") as collector:
            status, response, _ = self.request(
                "/api/wifi/snapshot",
                body,
                {"Content-Type": "application/json"},
            )

        self.assertEqual(status, 400)
        self.assertEqual(json.loads(response)["error"], "Invalid JSON")
        collector.assert_not_called()

    def test_json_body_must_be_strict_utf8(self):
        invalid_bodies = (
            b"\xff{}",
            "{}".encode("utf-16"),
            "{}".encode("utf-32"),
            b"\xef\xbb\xbf{}",
        )
        with patch("web_app.collect_snapshot") as collector:
            for body in invalid_bodies:
                with self.subTest(body=body):
                    status, response, _ = self.request(
                        "/api/wifi/snapshot",
                        body,
                        {"Content-Type": "application/json; charset=utf-8"},
                    )
                    self.assertEqual(status, 400)
                    self.assertEqual(json.loads(response)["error"], "Invalid JSON")
        collector.assert_not_called()

    def test_strict_json_accepts_utf8_unicode_text(self):
        parsed = strict_json_loads('{"label":"café"}'.encode("utf-8"))
        self.assertEqual(parsed, {"label": "café"})

    def test_rejects_cross_origin_and_non_json(self):
        payload = b'{"local_port":8765,"remote_port":8766,"samples":1}'
        status, _, _ = self.request("/api/runs", payload, {"Content-Type": "application/json", "Origin": "https://example.com"})
        self.assertEqual(status, 403)
        status, _, _ = self.request("/api/runs", payload, {"Content-Type": "text/plain"})
        self.assertEqual(status, 415)

    def test_content_type_allows_only_utf8_json_contract(self):
        invalid = (
            "application/json; charset=utf-16",
            "application/json; profile=diagnostic",
            "application/json; charset=utf-8; charset=utf-8",
            "application/json;",
        )
        for content_type in invalid:
            with self.subTest(content_type=content_type):
                status, body, _ = self.request(
                    "/api/wifi/snapshot",
                    b"{}",
                    {"Content-Type": content_type},
                )
                self.assertEqual(status, 415)
                self.assertEqual(json.loads(body)["error"], "Expected application/json")

        snapshot = unavailable("measurements_unavailable")
        with patch("web_app.collect_snapshot", return_value=snapshot):
            status, body, _ = self.request(
                "/api/wifi/snapshot",
                b"{}",
                {"Content-Type": "Application/JSON; Charset=UTF-8"},
            )
        self.assertEqual(status, 200)
        response = json.loads(body)
        self.assertFalse(response["available"])
        self.assertEqual(response["reason_code"], "measurements_unavailable")

    def test_rejects_invalid_counts(self):
        payload = json.dumps({"local_port": 8765, "remote_port": 8766, "samples": 100}).encode()
        status, _, _ = self.request("/api/runs", payload, {"Content-Type": "application/json"})
        self.assertEqual(status, 400)

    def test_rejects_bool_as_port_and_oversized_body(self):
        payload = json.dumps({"local_port": True, "remote_port": 8766, "samples": 1}).encode()
        status, _, _ = self.request("/api/runs", payload, {"Content-Type": "application/json"})
        self.assertEqual(status, 400)
        status, _, _ = self.request("/api/runs", b"x" * 1025, {"Content-Type": "application/json"})
        self.assertEqual(status, 413)

    def test_offline_assistant_uses_run_outcomes(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(2)
            port = listener.getsockname()[1]
            payload = json.dumps({"local_port": port, "remote_port": port, "samples": 1}).encode()
            status, body, _ = self.request("/api/runs", payload, {"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        request = json.dumps({"mode": "offline", "report": json.loads(body), "provider_consent": False}).encode()
        status, body, _ = self.request("/api/assistant", request, {"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        result = json.loads(body)
        self.assertEqual(result["next_action"], "repeat_run")
        self.assertNotIn("both services", result["action"]["instruction"])
        self.assertEqual(result["confidence"], "inconclusive")
        self.assertEqual(result["evidence_ids"], ["remote.outcomes"])

    def test_assistant_rejects_forged_outcomes_after_a_real_run(self):
        observation = {"outcome": "connected", "dns_ms": 0.1, "connect_ms": 0.2}
        payload = json.dumps({"local_port": 8765, "remote_port": 8766, "samples": 1}).encode()
        with patch("web_app.probe", return_value=observation):
            status, body, _ = self.request("/api/runs", payload, {"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        report = json.loads(body)
        forged = deepcopy(report)
        forged["remote"]["outcomes"]["connected"] = 0
        forged["remote"]["outcomes"]["refused"] = 1

        for candidate, expected_status in ((forged, 409), (report, 200)):
            with self.subTest(expected_status=expected_status):
                request = json.dumps({"mode": "offline", "report": candidate, "provider_consent": False}).encode()
                actual_status, _, _ = self.request(
                    "/api/assistant", request, {"Content-Type": "application/json"}
                )
                self.assertEqual(actual_status, expected_status)

        calls_before = self.server.gemini_calls
        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-only-secret"}),
            patch("web_app.gemini_suggestion") as provider,
        ):
            request = json.dumps({"mode": "gemini", "report": forged, "provider_consent": True}).encode()
            status, _, _ = self.request(
                "/api/assistant", request, {"Content-Type": "application/json"}
            )
        self.assertEqual(status, 409)
        provider.assert_not_called()
        self.assertEqual(self.server.gemini_calls, calls_before)

    def test_failed_rerun_invalidates_previous_assistant_evidence(self):
        payload = json.dumps({"local_port": 8765, "remote_port": 8766, "samples": 1}).encode()
        observation = {"outcome": "connected", "dns_ms": 0.1, "connect_ms": 0.2}
        with patch("web_app.probe", return_value=observation):
            status, body, _ = self.request("/api/runs", payload, {"Content-Type": "application/json"})
        self.assertEqual(status, 200)

        with patch("web_app.probe", side_effect=RuntimeError("private-marker")):
            failed_status, _, _ = self.request("/api/runs", payload, {"Content-Type": "application/json"})
        self.assertEqual(failed_status, 503)

        request = json.dumps({"mode": "offline", "report": json.loads(body), "provider_consent": False}).encode()
        assistant_status, _, _ = self.request("/api/assistant", request, {"Content-Type": "application/json"})
        self.assertEqual(assistant_status, 409)

    def test_assistant_rejects_previous_run_with_identical_outcomes(self):
        payload = json.dumps({"local_port": 8765, "remote_port": 8766, "samples": 1}).encode()
        observation = {"outcome": "connected", "dns_ms": 0.1, "connect_ms": 0.2}
        with patch("web_app.probe", return_value=observation):
            first_status, first_body, _ = self.request("/api/runs", payload, {"Content-Type": "application/json"})
            second_status, second_body, _ = self.request("/api/runs", payload, {"Content-Type": "application/json"})
        self.assertEqual((first_status, second_status), (200, 200))
        first = json.loads(first_body)
        second = json.loads(second_body)
        self.assertEqual(first["local"]["outcomes"], second["local"]["outcomes"])
        self.assertEqual(first["remote"]["outcomes"], second["remote"]["outcomes"])
        for report, expected_status in ((first, 409), (second, 200)):
            with self.subTest(expected_status=expected_status):
                request = json.dumps({"mode": "offline", "report": report, "provider_consent": False}).encode()
                status, _, _ = self.assistant_request_after_previous_response(request)
                self.assertEqual(status, expected_status)
        self.assertNotEqual(first["run_id"], second["run_id"])

        calls_before = self.server.gemini_calls
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-only-secret"}), patch("web_app.gemini_suggestion") as provider:
            request = json.dumps({"mode": "gemini", "report": first, "provider_consent": True}).encode()
            status, _, _ = self.assistant_request_after_previous_response(request)
        self.assertEqual(status, 409)
        provider.assert_not_called()
        self.assertEqual(self.server.gemini_calls, calls_before)

    def test_assistant_rejects_missing_or_malformed_run_identifier(self):
        payload = json.dumps({"local_port": 8765, "remote_port": 8766, "samples": 1}).encode()
        observation = {"outcome": "connected", "dns_ms": 0.1, "connect_ms": 0.2}
        with patch("web_app.probe", return_value=observation):
            status, body, _ = self.request("/api/runs", payload, {"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        for run_id in (None, True, "", "not-a-run-id"):
            with self.subTest(run_id=run_id):
                report = json.loads(body)
                if run_id is None:
                    del report["run_id"]
                else:
                    report["run_id"] = run_id
                request = json.dumps({"mode": "offline", "report": report, "provider_consent": False}).encode()
                rejected, _, _ = self.assistant_request_after_previous_response(request)
                self.assertEqual(rejected, 400)

    def test_provider_wait_does_not_block_loopback_collection(self):
        run_payload = json.dumps(
            {"local_port": 8765, "remote_port": 8766, "samples": 1}
        ).encode()
        started = threading.Event()
        release = threading.Event()
        assistant_response = []

        def slow_suggestion(_report, _key):
            started.set()
            if not release.wait(timeout=2):
                raise ValueError("test provider wait expired")
            return {"next_action": "repeat_run"}

        def request_suggestion():
            assistant_response.append(
                self.request(
                    "/api/assistant",
                    assistant_payload,
                    {"Content-Type": "application/json"},
                )
            )

        observation = {
            "outcome": "connected",
            "dns_ms": 0.1,
            "connect_ms": 0.2,
        }
        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-only-secret"}),
            patch("web_app.gemini_suggestion", side_effect=slow_suggestion),
            patch("web_app.probe", return_value=observation),
        ):
            initial_status, initial_body, _ = self.request(
                "/api/runs", run_payload, {"Content-Type": "application/json"}
            )
            self.assertEqual(initial_status, 200)
            assistant_payload = json.dumps(
                {"mode": "gemini", "report": json.loads(initial_body), "provider_consent": True}
            ).encode()
            thread = threading.Thread(target=request_suggestion)
            thread.start()
            self.assertTrue(started.wait(timeout=1))
            duplicate_status, duplicate_body, _ = self.request(
                "/api/assistant",
                assistant_payload,
                {"Content-Type": "application/json"},
            )
            run_status, _, _ = self.request(
                "/api/runs",
                run_payload,
                {"Content-Type": "application/json"},
            )
            release.set()
            thread.join(timeout=2)

        self.assertFalse(thread.is_alive())
        self.assertEqual(duplicate_status, 429)
        self.assertEqual(
            json.loads(duplicate_body),
            {"error": "An assistant request is already active"},
        )
        self.assertEqual(run_status, 200)
        self.assertEqual(assistant_response[0][0], 409)
        self.assertEqual(
            json.loads(assistant_response[0][1]),
            {"error": "Evidence changed during the assistant request"},
        )

    def test_unconfigured_gemini_does_not_call_provider(self):
        outcomes = {key: 0 for key in ("connected", "refused", "timeout", "dns_error", "connect_error")}
        outcomes["connected"] = 1
        report = {"scope": "loopback TCP services only", "samples_per_service": 1, "local": {"outcomes": outcomes}, "remote": {"outcomes": outcomes}}
        request = json.dumps({"mode": "gemini", "report": report, "provider_consent": True}).encode()
        status, _, _ = self.request("/api/assistant", request, {"Content-Type": "application/json"})
        self.assertEqual(status, 503)

    def test_busy_port_reports_next_action(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            port = listener.getsockname()[1]
            result = subprocess.run([sys.executable, "web_app.py", "--port", str(port)], capture_output=True, text=True, timeout=3)
        self.assertEqual(result.returncode, 2)
        self.assertIn("already in use", result.stderr)
        self.assertIn("--port", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_gemini_requires_explicit_boolean_consent(self):
        outcomes = {key: 0 for key in ("connected", "refused", "timeout", "dns_error", "connect_error")}
        outcomes["connected"] = 1
        report = {"scope": "loopback TCP services only", "samples_per_service": 1, "local": {"outcomes": outcomes}, "remote": {"outcomes": outcomes}}
        calls_before = self.server.gemini_calls
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-only-secret"}), patch("web_app.gemini_suggestion") as provider:
            for consent, expected_status in ((False, 403), (1, 400), ("true", 400), (None, 400)):
                with self.subTest(consent=consent):
                    request = json.dumps({"mode": "gemini", "report": report, "provider_consent": consent}).encode()
                    status, _, _ = self.request("/api/assistant", request, {"Content-Type": "application/json"})
                    self.assertEqual(status, expected_status)
            missing = json.dumps({"mode": "gemini", "report": report}).encode()
            status, _, _ = self.request("/api/assistant", missing, {"Content-Type": "application/json"})
            self.assertEqual(status, 400)
            offline = json.dumps({"mode": "offline", "report": report, "provider_consent": True}).encode()
            status, _, _ = self.request("/api/assistant", offline, {"Content-Type": "application/json"})
            self.assertEqual(status, 400)
        provider.assert_not_called()
        self.assertEqual(self.server.gemini_calls, calls_before)

    def test_wifi_snapshot_endpoint_excludes_identifiers(self):
        snapshot = {"schema_version": 1, "available": True, "reason_code": None, "reason": None, "measurements": {"rssi_dbm": -58, "noise_dbm": -92, "snr_db": 34, "channel": 44, "transmit_rate_mbps": 720.0}, "privacy": PRIVACY_NOTICE}
        with patch("web_app.collect_snapshot", return_value=snapshot):
            get_status, _, _ = self.request("/api/wifi/snapshot")
            status, body, _ = self.request(
                "/api/wifi/snapshot", b"{}", {"Content-Type": "application/json"}
            )
        self.assertEqual(get_status, 404)
        self.assertEqual(status, 200)
        response = json.loads(body)
        self.assertEqual(response["measurements"]["snr_db"], 34)
        self.assertIsNone(response["reason_code"])
        self.assertNotIn("ssid", response)
        self.assertNotIn("bssid", response)

    def test_wifi_snapshot_endpoint_rejects_collector_schema_drift(self):
        snapshot = {**unavailable("measurements_unavailable"), "ssid": "private-marker"}
        with patch("web_app.collect_snapshot", return_value=snapshot):
            status, body, _ = self.request(
                "/api/wifi/snapshot", b"{}", {"Content-Type": "application/json"}
            )
        self.assertEqual(status, 503)
        self.assertNotIn(b"private-marker", body)
        self.assertNotIn(b"ssid", body.lower())

    def test_wifi_snapshot_endpoint_rejects_noncanonical_reason(self):
        snapshot = unavailable("measurements_unavailable")
        snapshot["reason"] = "private-marker"
        with patch("web_app.collect_snapshot", return_value=snapshot):
            status, body, _ = self.request(
                "/api/wifi/snapshot", b"{}", {"Content-Type": "application/json"}
            )

        self.assertEqual(status, 503)
        self.assertNotIn(b"private-marker", body)

    def test_wifi_snapshot_endpoint_contains_collector_exception(self):
        with patch("web_app.collect_snapshot", side_effect=RuntimeError("private-marker")):
            status, body, _ = self.request(
                "/api/wifi/snapshot", b"{}", {"Content-Type": "application/json"}
            )
        self.assertEqual(status, 503)
        self.assertNotIn(b"private-marker", body)

        snapshot = unavailable("measurements_unavailable")
        with patch("web_app.collect_snapshot", return_value=snapshot):
            next_status, _, _ = self.request(
                "/api/wifi/snapshot", b"{}", {"Content-Type": "application/json"}
            )
        self.assertEqual(next_status, 200)

    def test_gemini_error_does_not_expose_key(self):
        observation = {"outcome": "connected", "dns_ms": 0.1, "connect_ms": 0.2}
        run_payload = json.dumps({"local_port": 8765, "remote_port": 8766, "samples": 1}).encode()
        with patch("web_app.probe", return_value=observation):
            run_status, run_body, _ = self.request("/api/runs", run_payload, {"Content-Type": "application/json"})
        self.assertEqual(run_status, 200)
        request = json.dumps({"mode": "gemini", "report": json.loads(run_body), "provider_consent": True}).encode()
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-only-secret"}), patch("web_app.gemini_suggestion", side_effect=ValueError("test-only-secret")):
            status, body, _ = self.request("/api/assistant", request, {"Content-Type": "application/json"})
        self.assertEqual(status, 502)
        self.assertNotIn(b"test-only-secret", body)


if __name__ == "__main__":
    unittest.main()
