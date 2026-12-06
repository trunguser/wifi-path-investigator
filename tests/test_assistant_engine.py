import json
import unittest

from assistant_engine import gemini_suggestion, normalize_report, offline_suggestion


def report(local_connected=2, remote_refused=2):
    return {
        "scope": "loopback TCP services only",
        "samples_per_service": 2,
        "local": {"outcomes": {"connected": local_connected, "refused": 2 - local_connected, "timeout": 0, "dns_error": 0, "connect_error": 0}},
        "remote": {"outcomes": {"connected": 2 - remote_refused, "refused": remote_refused, "timeout": 0, "dns_error": 0, "connect_error": 0}},
        "assessment": "untrusted text",
        "target": "do-not-send.example",
    }


class AssistantEngineTests(unittest.TestCase):
    def test_offline_step_is_grounded(self):
        result = offline_suggestion(report())
        self.assertEqual(result["step_id"], "inspect_comparison")
        self.assertEqual(result["evidence"], "remote.outcomes")

    def test_untrusted_fields_do_not_reach_provider(self):
        def fake_transport(request):
            payload = json.loads(request.data)
            self.assertNotIn("do-not-send.example", json.dumps(payload))
            self.assertNotIn("untrusted text", json.dumps(payload))
            self.assertEqual(request.get_header("X-goog-api-key"), "test-only-key")
            return json.dumps({"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": '{"step_id":"inspect_comparison"}'}]}]}).encode()

        result = gemini_suggestion(report(), "test-only-key", fake_transport)
        self.assertEqual(result["step_id"], "inspect_comparison")
        self.assertIn("local rules", result["source"])

    def test_unapproved_model_action_is_rejected(self):
        def fake_transport(request):
            return json.dumps({"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": '{"step_id":"change_router_password"}'}]}]}).encode()

        with self.assertRaisesRegex(ValueError, "usable suggestion"):
            gemini_suggestion(report(), "test-only-key", fake_transport)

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
