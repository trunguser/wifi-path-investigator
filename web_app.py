import argparse
import errno
import json
import os
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from path_probe import probe, summarize
from assistant_engine import gemini_suggestion, normalize_report, offline_suggestion
from strict_json import InvalidJsonValue, strict_json_loads
from wifi_radio import collect_snapshot, validate_public_snapshot


ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
WEB_ROOT = Path(__file__).resolve().parent / "web"
CONTENT_LENGTH_RE = re.compile(r"[0-9]{1,10}")
JSON_CONTENT_TYPE_RE = re.compile(
    r"application/json(?:[ \t]*;[ \t]*charset[ \t]*=[ \t]*utf-8)?",
    re.IGNORECASE,
)
MAX_REQUEST_HEADER_BYTES = 16 * 1024


def parse_content_length(value):
    if not isinstance(value, str) or CONTENT_LENGTH_RE.fullmatch(value) is None:
        raise ValueError("invalid content length")
    return int(value)


def supported_json_content_type(value):
    return (
        isinstance(value, str)
        and JSON_CONTENT_TYPE_RE.fullmatch(value.strip(" \t")) is not None
    )


def read_request_body(stream, connection, length, timeout):
    deadline = time.monotonic() + timeout
    chunks = []
    remaining = length
    while remaining:
        time_left = deadline - time.monotonic()
        if time_left <= 0:
            raise TimeoutError("request body deadline expired")
        connection.settimeout(time_left)
        chunk = stream.read1(min(remaining, 4096))
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


class HeaderLimitExceeded(ValueError):
    pass


class HeaderDeadlineReader:
    def __init__(self, stream, connection, timeout):
        self.stream = stream
        self.connection = connection
        self.deadline = time.monotonic() + timeout
        self.byte_limit = None
        self.bytes_read = 0

    def start_limit(self, byte_limit):
        self.byte_limit = byte_limit
        self.bytes_read = 0

    def readline(self, limit=-1):
        data = bytearray()
        while limit < 0 or len(data) < limit:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("request header deadline expired")
            if self.byte_limit is not None and self.bytes_read >= self.byte_limit:
                raise HeaderLimitExceeded("request headers exceed the byte limit")
            self.connection.settimeout(remaining)
            character = self.stream.read(1)
            if not character:
                break
            data.extend(character)
            self.bytes_read += 1
            if character == b"\n":
                break
        return bytes(data)

    def close(self):
        self.stream.close()


def interpret_loopback(local, remote, samples, *, same_port):
    if same_port:
        return (
            "Both groups tested the same loopback port. "
            f"TCP connections succeeded in {local['outcomes']['connected']} of {samples} reference "
            f"samples and {remote['outcomes']['connected']} of {samples} comparison samples. "
            "This run did not exercise a Wi-Fi link."
        )
    if local["outcomes"]["connected"] < samples:
        return "The reference service did not accept every connection. Check that it is running and listening on the selected port."
    if remote["outcomes"]["connected"] == samples:
        return "Both loopback services accepted every connection. This run did not exercise a Wi-Fi link."
    if remote["outcomes"]["refused"] == samples:
        return "The comparison loopback port refused every connection. This is consistent with no service listening there; it is not a Wi-Fi failure."
    return "The comparison service produced mixed or incomplete outcomes. Inspect its local state; this run did not exercise a Wi-Fi link."


def create_server(port=8787):
    run_lock = threading.Lock()
    radio_lock = threading.Lock()
    assistant_lock = threading.Lock()
    evidence_lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.rfile = HeaderDeadlineReader(
                self.rfile,
                self.connection,
                self.server.request_header_timeout,
            )

        def parse_request(self):
            reader = self.rfile
            reader.start_limit(self.server.max_request_header_bytes)
            try:
                return super().parse_request()
            except HeaderLimitExceeded:
                self.close_connection = True
                self.send_error(431)
                return False
            finally:
                self.rfile = reader.stream
                self.connection.settimeout(self.server.request_header_timeout)

        def send_response(self, code, message=None):
            self.log_request(code)
            self.send_response_only(code, message)
            self.send_header("Date", self.date_time_string())

        def respond(
            self,
            status,
            body,
            content_type="application/json; charset=utf-8",
            extra_headers=None,
        ):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'self'")
            for name, value in (extra_headers or {}).items():
                self.send_header(name, value)
            try:
                self.end_headers()
                self.wfile.write(body)
            except (ConnectionError, TimeoutError):
                self.close_connection = True

        def error(self, status, message):
            self.respond(status, json.dumps({"error": message}).encode("utf-8"))

        def send_error(self, code, message=None, explain=None):
            if code == 501:
                return self.respond(
                    405,
                    json.dumps({"error": "Method not allowed"}).encode("utf-8"),
                    extra_headers={"Allow": "GET, POST"},
                )
            self.error(code if 400 <= code <= 599 else 500, "Invalid HTTP request")

        def request_headers(self, names):
            values = {}
            for name in names:
                entries = self.headers.get_all(name, [])
                if len(entries) > 1:
                    return None
                values[name] = entries[0] if entries else None
            if self.headers.get_all("Transfer-Encoding", []):
                return None
            return values

        def permitted_host(self, host):
            return host == f"127.0.0.1:{self.server.server_port}"

        def do_GET(self):
            headers = self.request_headers(("Host",))
            if headers is None:
                return self.error(400, "Ambiguous request")
            if not self.permitted_host(headers["Host"]):
                return self.error(403, "Open this app using 127.0.0.1")
            if self.path == "/api/assistant/status":
                configured = bool(os.environ.get("GEMINI_API_KEY"))
                return self.respond(200, json.dumps({"gemini_available": configured, "gemini_calls_remaining": max(0, 5 - self.server.gemini_calls) if configured else 0}).encode("utf-8"))
            asset = ASSETS.get(self.path)
            if asset is None:
                return self.error(404, "Not found")
            filename, content_type = asset
            self.respond(200, (WEB_ROOT / filename).read_bytes(), content_type)

        def do_POST(self):
            headers = self.request_headers(
                ("Host", "Origin", "Content-Type", "Content-Length")
            )
            if headers is None:
                return self.error(400, "Ambiguous request")
            if not self.permitted_host(headers["Host"]) or headers["Origin"] not in (
                None,
                f"http://127.0.0.1:{self.server.server_port}",
            ):
                return self.error(403, "Request origin is not allowed")
            if self.path not in ("/api/runs", "/api/assistant", "/api/wifi/snapshot"):
                return self.error(404, "Not found")
            if not supported_json_content_type(headers["Content-Type"]):
                return self.error(415, "Expected application/json")
            if headers["Content-Length"] is None:
                return self.error(400, "Missing content length")
            try:
                length = parse_content_length(headers["Content-Length"])
            except ValueError:
                return self.error(400, "Invalid content length")
            if not 1 <= length <= (4096 if self.path == "/api/assistant" else 1024):
                return self.error(413, "Request is too large or empty")
            previous_timeout = self.connection.gettimeout()
            try:
                body = read_request_body(
                    self.rfile,
                    self.connection,
                    length,
                    self.server.request_body_timeout,
                )
            except TimeoutError:
                self.close_connection = True
                body = None
            finally:
                self.connection.settimeout(previous_timeout)
            if body is None:
                return self.error(408, "Request body timed out")
            if len(body) != length:
                return self.error(400, "Incomplete request body")
            try:
                payload = strict_json_loads(body)
            except (UnicodeError, json.JSONDecodeError, InvalidJsonValue):
                return self.error(400, "Invalid JSON")
            if self.path == "/api/wifi/snapshot":
                if payload != {}:
                    return self.error(400, "Expected an empty object")
                if not radio_lock.acquire(blocking=False):
                    return self.error(429, "A Wi-Fi measurement is already active")
                try:
                    try:
                        snapshot = validate_public_snapshot(collect_snapshot())
                    except Exception:
                        return self.error(503, "Wi-Fi evidence is unavailable")
                    return self.respond(200, json.dumps(snapshot).encode("utf-8"))
                finally:
                    radio_lock.release()
            if self.path == "/api/assistant":
                return self.assist(payload, assistant_lock)
            if not isinstance(payload, dict) or set(payload) != {"local_port", "remote_port", "samples"}:
                return self.error(400, "Expected local_port, remote_port and samples")
            local_port, remote_port, samples = (payload[k] for k in ("local_port", "remote_port", "samples"))
            if any(type(value) is not int for value in (local_port, remote_port, samples)) or not all(1 <= p <= 65535 for p in (local_port, remote_port)) or not 1 <= samples <= 10:
                return self.error(400, "Ports must be 1..65535 and samples 1..10")
            if not run_lock.acquire(blocking=False):
                return self.error(429, "A run is already active")
            try:
                with evidence_lock:
                    self.server.latest_run_report = None
                    self.server.latest_run_id = None
                    self.server.run_generation += 1
                try:
                    local_samples = []
                    remote_samples = []
                    for _ in range(samples):
                        local_samples.append(probe("127.0.0.1", local_port, 0.5))
                        remote_samples.append(probe("127.0.0.1", remote_port, 0.5))
                    local = summarize(local_samples)
                    remote = summarize(remote_samples)
                    run_id = secrets.token_urlsafe(16)
                    result = {
                        "schema_version": 2,
                        "run_id": run_id,
                        "scope": "loopback TCP services only",
                        "samples_per_service": samples,
                        "local": local,
                        "remote": remote,
                        "assessment": interpret_loopback(
                            local, remote, samples, same_port=local_port == remote_port
                        ),
                        "limitation": "This run cannot measure or diagnose Wi-Fi radio quality.",
                    }
                    normalized = normalize_report(result)
                    body = json.dumps(result).encode("utf-8")
                except Exception:
                    return self.error(503, "Diagnostic evidence is unavailable")
                with evidence_lock:
                    self.server.latest_run_report = normalized
                    self.server.latest_run_id = run_id
                return self.respond(200, body)
            finally:
                run_lock.release()

        def assist(self, payload, assistant_lock):
            if (
                not isinstance(payload, dict)
                or set(payload) != {"report", "mode", "provider_consent"}
                or payload["mode"] not in ("offline", "gemini")
            ):
                return self.error(400, "Expected report, mode and provider_consent")
            consent = payload["provider_consent"]
            if type(consent) is not bool:
                return self.error(400, "provider_consent must be boolean")
            if payload["mode"] == "offline" and consent:
                return self.error(400, "Offline mode cannot request provider consent")
            if payload["mode"] == "gemini" and not consent:
                return self.error(403, "Provider consent is required")
            if not assistant_lock.acquire(blocking=False):
                return self.error(429, "An assistant request is already active")
            try:
                try:
                    report = normalize_report(payload["report"])
                except ValueError:
                    return self.error(400, "Unable to interpret this report")
                if payload["mode"] == "gemini" and not os.environ.get("GEMINI_API_KEY"):
                    return self.error(503, "Gemini is not configured on this server")
                run_id = payload["report"].get("run_id")
                if type(run_id) is not str or re.fullmatch(r"[A-Za-z0-9_-]{22}", run_id) is None:
                    return self.error(400, "Invalid run identifier")
                with evidence_lock:
                    current_report = (
                        report == self.server.latest_run_report
                        and self.server.latest_run_id is not None
                        and secrets.compare_digest(run_id, self.server.latest_run_id)
                    )
                    generation = self.server.run_generation
                if not current_report:
                    return self.error(409, "Run a new measurement before requesting a step")
                if payload["mode"] == "offline":
                    result = offline_suggestion(report)
                else:
                    key = os.environ.get("GEMINI_API_KEY")
                    if self.server.gemini_calls >= 5:
                        return self.error(429, "Gemini call limit reached for this server session")
                    self.server.gemini_calls += 1
                    try:
                        result = gemini_suggestion(report, key)
                    except ValueError:
                        return self.error(502, "Gemini did not return a usable suggestion")
                with evidence_lock:
                    current_generation = generation == self.server.run_generation
                if not current_generation:
                    return self.error(409, "Evidence changed during the assistant request")
                self.respond(200, json.dumps(result).encode("utf-8"))
            finally:
                assistant_lock.release()

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.gemini_calls = 0
    server.latest_run_report = None
    server.latest_run_id = None
    server.run_generation = 0
    server.max_request_header_bytes = MAX_REQUEST_HEADER_BYTES
    server.request_header_timeout = 2.0
    server.request_body_timeout = 2.0
    return server


def main():
    parser = argparse.ArgumentParser(description="Run the loopback web investigation lab")
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be 1..65535")
    try:
        server = create_server(args.port)
    except OSError as error:
        if error.errno == errno.EADDRINUSE:
            parser.exit(2, f"Port {args.port} is already in use. Stop the previous server or run: python3 web_app.py --port {args.port + 1 if args.port < 65535 else 8787}\n")
        raise
    print(f"Open http://127.0.0.1:{server.server_port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
