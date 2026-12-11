import unittest

from strict_json import InvalidJsonValue, MAX_JSON_NESTING, strict_json_loads


class StrictJsonTests(unittest.TestCase):
    def test_nesting_limit_is_explicit(self):
        accepted = "[" * MAX_JSON_NESTING + "0" + "]" * MAX_JSON_NESTING
        rejected = "[" * (MAX_JSON_NESTING + 1) + "0" + "]" * (MAX_JSON_NESTING + 1)

        self.assertIsNotNone(strict_json_loads(accepted))
        with self.assertRaisesRegex(InvalidJsonValue, "nesting exceeds"):
            strict_json_loads(rejected)

    def test_brackets_inside_strings_do_not_consume_nesting_budget(self):
        document = '{"text":"' + "[{" * 100 + '\\\"' + "}]" * 100 + '"}'

        parsed = strict_json_loads(document)

        self.assertIn("[{", parsed["text"])


if __name__ == "__main__":
    unittest.main()
