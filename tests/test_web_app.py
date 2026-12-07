import json
import os
import socket
import subprocess
import sys
import threading
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

from web_app import create_server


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

    def request(self, path, data=None, headers=None):
        request = urllib.request.Request(self.base + path, data=data, headers=headers or {})
        try:
            with urllib.request.urlopen(request, timeout=3) as response:
                return response.status, response.read(), response.headers
        except urllib.error.HTTPError as response:
            with response:
                return response.code, response.read(), response.headers

    def test_static_page_and_security_headers(self):
        status, body, headers = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn(b"Loopback Lab", body)
        self.assertEqual(headers["X-Frame-Options"], "DENY")
        self.assertEqual(headers["Cache-Control"], "no-store")
        for asset in ("/app.js", "/style.css"):
            asset_status, asset_body, _ = self.request(asset)
            self.assertEqual(asset_status, 200)
            self.assertTrue(asset_body)

    def test_only_expected_assets(self):
        status, _, _ = self.request("/../path_probe.py")
        self.assertEqual(status, 404)

    def test_open_and_closed_services(self):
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

    def test_rejects_cross_origin_and_non_json(self):
        payload = b'{"local_port":8765,"remote_port":8766,"samples":1}'
        status, _, _ = self.request("/api/runs", payload, {"Content-Type": "application/json", "Origin": "https://example.com"})
        self.assertEqual(status, 403)
        status, _, _ = self.request("/api/runs", payload, {"Content-Type": "text/plain"})
        self.assertEqual(status, 415)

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
        request = json.dumps({"mode": "offline", "report": json.loads(body)}).encode()
        status, body, _ = self.request("/api/assistant", request, {"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["step_id"], "repeat_run")

    def test_unconfigured_gemini_does_not_call_provider(self):
        outcomes = {key: 0 for key in ("connected", "refused", "timeout", "dns_error", "connect_error")}
        outcomes["connected"] = 1
        report = {"scope": "loopback TCP services only", "samples_per_service": 1, "local": {"outcomes": outcomes}, "remote": {"outcomes": outcomes}}
        request = json.dumps({"mode": "gemini", "report": report}).encode()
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

    def test_wifi_snapshot_endpoint_excludes_identifiers(self):
        snapshot = {"schema_version": 1, "available": True, "reason": None, "measurements": {"rssi_dbm": -58, "noise_dbm": -92, "snr_db": 34, "channel": 44, "transmit_rate_mbps": 720.0}, "privacy": "No identifiers"}
        with patch("web_app.collect_snapshot", return_value=snapshot):
            status, body, _ = self.request("/api/wifi/snapshot")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["measurements"]["snr_db"], 34)
        self.assertNotIn(b"ssid", body.lower())
        self.assertNotIn(b"bssid", body.lower())

    def test_gemini_error_does_not_expose_key(self):
        outcomes = {key: 0 for key in ("connected", "refused", "timeout", "dns_error", "connect_error")}
        outcomes["connected"] = 1
        report = {"scope": "loopback TCP services only", "samples_per_service": 1, "local": {"outcomes": outcomes}, "remote": {"outcomes": outcomes}}
        request = json.dumps({"mode": "gemini", "report": report}).encode()
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-only-secret"}), patch("web_app.gemini_suggestion", side_effect=ValueError("test-only-secret")):
            status, body, _ = self.request("/api/assistant", request, {"Content-Type": "application/json"})
        self.assertEqual(status, 502)
        self.assertNotIn(b"test-only-secret", body)


if __name__ == "__main__":
    unittest.main()
