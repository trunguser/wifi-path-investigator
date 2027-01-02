import json
import unittest
from unittest.mock import Mock, patch

from assistant_engine import (
    RejectProviderRedirects,
    gemini_suggestion,
    normalize_report,
    offline_suggestion,
)


def report(local_connected=2, remote_refused=2):
    return {
        "scope": "loopback TCP services only",
        "samples_per_service": 2,
        "local": {"outcomes": {"connected": local_connected, "refused": 2 - local_connected, "timeout": 0, "dns_error": 0, "connect_error": 0}},
        "remote": {"outcomes": {"connected": 2 - remote_refused, "refused": remote_refused, "timeout": 0, "dns_error": 0, "connect_error": 0}},
        "assessment": "untrusted text",
        "target": "do-not-send.example",
        "run_id": "private-run-marker",
    }


class AssistantEngineTests(unittest.TestCase):
    def test_offline_step_is_grounded(self):
        result = offline_suggestion(report())
        self.assertEqual(result["next_action"], "inspect_comparison")
        self.assertEqual(result["evidence_ids"], ["remote.outcomes"])
        self.assertEqual(result["confidence"], "observed")
        self.assertEqual(
            set(result),
            {
                "schema_version",
                "source",
                "summary",
                "confidence",
                "evidence_ids",
                "next_action",
                "action",
                "limitations",
            },
        )

    def test_untrusted_fields_do_not_reach_provider(self):
        def fake_transport(request):
            payload = json.loads(request.data)
            self.assertNotIn("do-not-send.example", json.dumps(payload))
            self.assertNotIn("untrusted text", json.dumps(payload))
            self.assertNotIn("private-run-marker", json.dumps(payload))
            self.assertEqual(request.get_header("X-goog-api-key"), "test-only-key")
            return json.dumps({"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": '{"step_id":"inspect_comparison"}'}]}]}).encode()

        result = gemini_suggestion(report(), "test-only-key", fake_transport)
        self.assertEqual(result["next_action"], "inspect_comparison")
        self.assertIn("local rules", result["source"])

    def test_default_provider_transport_rejects_redirects(self):
        raw = json.dumps({
            "status": "completed",
            "steps": [{
                "type": "model_output",
                "content": [{
                    "type": "text",
                    "text": '{"step_id":"inspect_comparison"}',
                }],
            }],
        }).encode()
        response = Mock()
        response.read.return_value = raw
        response.headers.get_content_type.return_value = "application/json"
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        opener = Mock()
        opener.open.return_value = response

        with patch(
            "assistant_engine.urllib.request.build_opener",
            return_value=opener,
        ) as build:
            result = gemini_suggestion(report(), "test-only-key")

        self.assertIsInstance(build.call_args.args[0], RejectProviderRedirects)
        request = opener.open.call_args.args[0]
        self.assertEqual(request.get_header("X-goog-api-key"), "test-only-key")
        self.assertEqual(opener.open.call_args.kwargs["timeout"], 8)
        self.assertEqual(result["next_action"], "inspect_comparison")

    def test_default_provider_transport_rejects_non_json_media_type(self):
        raw = json.dumps({
            "status": "completed",
            "steps": [{
                "type": "model_output",
                "content": [{
                    "type": "text",
                    "text": '{"step_id":"inspect_comparison"}',
                }],
            }],
        }).encode()
        response = Mock()
        response.read.return_value = raw
        response.headers.get_content_type.return_value = "text/plain"
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        opener = Mock()
        opener.open.return_value = response

        with patch(
            "assistant_engine.urllib.request.build_opener",
            return_value=opener,
        ):
            with self.assertRaisesRegex(ValueError, "usable suggestion"):
                gemini_suggestion(report(), "test-only-key")

    def test_redirect_handler_does_not_create_a_follow_up_request(self):
        handler = RejectProviderRedirects()

        redirected = handler.redirect_request(
            Mock(),
            None,
            302,
            "Found",
            {},
            "https://redirect.invalid/collect",
        )

        self.assertIsNone(redirected)

    def test_inconclusive_step_cannot_claim_observed_confidence(self):
        all_connected = report(local_connected=2, remote_refused=0)
        result = offline_suggestion(all_connected)
        self.assertEqual(result["next_action"], "repeat_run")
        self.assertEqual(result["confidence"], "inconclusive")
        self.assertTrue(result["limitations"])

    def test_unapproved_model_action_is_rejected(self):
        def fake_transport(request):
            return json.dumps({"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": '{"step_id":"change_router_password"}'}]}]}).encode()

        with self.assertRaisesRegex(ValueError, "usable suggestion"):
            gemini_suggestion(report(), "test-only-key", fake_transport)

    def test_model_cannot_override_local_confidence(self):
        def fake_transport(request):
            return json.dumps({"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": '{"step_id":"inspect_comparison","confidence":"supported"}'}]}]}).encode()

        with self.assertRaisesRegex(ValueError, "usable suggestion"):
            gemini_suggestion(report(), "test-only-key", fake_transport)

    def test_ambiguous_provider_json_is_rejected(self):
        responses = (
            b'{"status":"failed","status":"completed","steps":[{"type":"model_output","content":[{"type":"text","text":"{\\"step_id\\":\\"inspect_comparison\\"}"}]}]}',
            b'{"status":"completed","steps":[{"type":"model_output","content":[{"type":"text","text":"{\\"step_id\\":\\"change_router_password\\",\\"step_id\\":\\"inspect_comparison\\"}"}]}]}',
            b'{"status":"completed","metadata":NaN,"steps":[{"type":"model_output","content":[{"type":"text","text":"{\\"step_id\\":\\"inspect_comparison\\"}"}]}]}',
            '{"status":"completed","steps":[{"type":"model_output","content":[{"type":"text","text":"{\\"step_id\\":\\"inspect_comparison\\"}"}]}]}'.encode("utf-16"),
            ('{"status":"completed","metadata":' + "[" * 65 + "0" + "]" * 65 + ',"steps":[]}').encode(),
        )
        for response in responses:
            with self.subTest(response=response):
                with self.assertRaisesRegex(ValueError, "usable suggestion"):
                    gemini_suggestion(
                        report(),
                        "test-only-key",
                        lambda request, response=response: response,
                    )

    def test_invalid_counts_are_rejected(self):
        invalid = report()
        invalid["local"]["outcomes"]["connected"] = 99
        with self.assertRaises(ValueError):
            normalize_report(invalid)

    def test_malformed_model_response_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "usable suggestion"):
            gemini_suggestion(report(), "test-only-key", lambda request: b"[]")


if __name__ == "__main__":
    unittest.main()
