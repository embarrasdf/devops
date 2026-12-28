import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "claude"))

from explain_failure import startup_error  # noqa: E402


class ExplainFailureTest(unittest.TestCase):
    def test_gives_the_error_when_claude_never_replied(self):
        result = {"type": "result", "is_error": True, "total_cost_usd": 0, "result": "401 Authentication failed"}
        self.assertEqual("401 Authentication failed", startup_error(json.dumps([{"type": "system"}, result])))
        self.assertEqual("no reason given", startup_error(json.dumps([{**result, "result": ""}])))

    def test_never_repeats_what_claude_wrote(self):
        result = {"type": "result", "is_error": True, "total_cost_usd": 0.2, "result": "Text from the review"}
        self.assertIsNone(startup_error(json.dumps([result])))

    def test_ignores_success_and_unreadable_files(self):
        for text in ("", "[]", json.dumps([{"type": "result", "is_error": False, "result": "Done"}])):
            self.assertIsNone(startup_error(text), text)


if __name__ == "__main__":
    unittest.main()
