import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "publish"))

from publish import (  # noqa: E402
    ApiError, hunk_lines, parse_findings, place_comments, publish, set_verdict_label, summarize,
)

PATCH = (
    "@@ -1,2 +1,3 @@\n a\n+b\n c\n@@ -10,2 +11,2 @@ fun x()\n-old\n+new\n d\n\\ No newline at end of file"
)
FILES = [{"filename": "src/A.kt", "patch": PATCH}, {"filename": "logo.png"}]
ENV = {
    "KIND": "code", "HEAD_SHA": "abcdef123456", "RUN_URL": "https://run", "REPO_URL": "https://repo",
    "FINGERPRINT": "f00", "AGENT_NAME": "Claude", "COMMIT": "1234567890", "OUTCOME": "", "PROBLEMS": "",
    "PR": "1", "GITHUB_REPOSITORY": "o/r",
}


class FakeGitHub:
    def __init__(self, items, error=None):
        self.items = items
        self.error = error
        self.calls = []

    def pages(self, _):
        return self.items

    def request(self, method, path, body=None):
        self.calls.append((method, path, body))
        if self.error:
            raise self.error


class PublishTest(unittest.TestCase):
    def test_finds_the_lines_a_patch_shows(self):
        self.assertEqual([{1, 2, 3}, {11, 12}], hunk_lines(PATCH))
        self.assertEqual([], hunk_lines(None))

    def test_keeps_only_well_formed_findings(self):
        comment = {"path": "src/A.kt", "line": 2, "body": "x"}
        malformed = [{"path": "a"}, None, {**comment, "line": "2"}, {**comment, "line": True}, {**comment, "body": " "}]
        parsed = parse_findings(json.dumps({"verdict": ["merge"], "comments": [comment, *malformed]}))
        self.assertEqual({"verdict": None, "comments": [{**comment, "start_line": None}]}, parsed)
        self.assertIsNone(parse_findings(""))
        self.assertEqual([], parse_findings("null")["comments"])

    def test_places_comments_only_on_lines_in_the_diff(self):
        def comment(line, start_line=None, path="src/A.kt"):
            return {"path": path, "line": line, "start_line": start_line, "body": "x"}

        placed, unplaced = place_comments(
            [comment(2), comment(3, 1), comment(12, 2), comment(7), comment(1, path="logo.png"), comment(1, path="B.kt")],
            FILES,
        )
        self.assertEqual([(2, None), (3, 1), (12, None)], [(p["line"], p.get("start_line")) for p in placed])
        self.assertEqual(3, len(unplaced))

    def test_writes_the_summary_for_each_outcome(self):
        def text(outcome, problems="", patch=""):
            return summarize("## Code review\n", [], outcome, problems, patch, ENV)

        self.assertRegex(text(""), r"Reviewed abcdef1 by Claude.*`/review`")
        self.assertIn("Committed [1234567](https://repo/commit/1234567890)", text("committed"))
        refused = text("refused", problems="no", patch="+```\n+x")
        self.assertIn("break the review policy", refused)
        self.assertIn("````diff\n+```\n+x\n````", refused)
        self.assertIn("no longer apply", text("conflict"))

    def test_replaces_only_its_own_verdict_label(self):
        github = FakeGitHub([{"name": "deps: hold"}, {"name": "bug"}])
        set_verdict_label(github, "o/r", 1, "accept")
        self.assertEqual([
            ("DELETE", "/repos/o/r/issues/1/labels/deps%3A%20hold", None),
            ("POST", "/repos/o/r/issues/1/labels", {"labels": ["deps: accept"]}),
        ], github.calls)

    def publish(self, github, findings, **env):
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            Path(directory, "review.md").write_text("## Code review")
            Path(directory, "findings.json").write_text(json.dumps(findings))
            return publish(github, {**ENV, "REVIEW_DIR": directory, **env})

    def test_comments_on_lines_without_approving_or_blocking(self):
        github = FakeGitHub(FILES)
        bodies = self.publish(github, {"comments": [{"path": "src/A.kt", "line": 2, "body": "Broken."}]})
        (method, path, review), = github.calls
        self.assertEqual(("POST", "/repos/o/r/pulls/1/reviews", "COMMENT"), (method, path, review["event"]))
        self.assertNotIn("Broken.", bodies["body"])
        self.assertNotIn("unpushed-body", bodies)

    def test_moves_line_comments_to_the_summary_when_github_refuses_them(self):
        github = FakeGitHub(FILES, error=ApiError("POST", "/", 422, "no"))
        findings = {"comments": [{"path": "src/A.kt", "line": 2, "body": "Broken."}]}
        bodies = self.publish(github, findings, OUTCOME="committed")
        self.assertIn("`src/A.kt:2`: Broken.", bodies["body"])
        self.assertIn("no longer apply", bodies["unpushed-body"])


if __name__ == "__main__":
    unittest.main()
