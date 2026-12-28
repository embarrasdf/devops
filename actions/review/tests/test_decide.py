import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "decide"))

from decide import MARKERS, ApiError, Skip, decide, parse_command  # noqa: E402

ALEX = {"login": "alex", "type": "User"}
MALLORY = {"login": "mallory", "type": "User"}
RENOVATE = {"login": "renovate[bot]", "type": "Bot"}
BOT = {"login": "embarrasdf-bot[bot]", "type": "Bot"}
REPO = "embarrasdf/palette"


def lockfile(sha):
    return {"filename": "core/gradle.lockfile", "status": "modified", "sha": sha}


class FakeGitHub:
    def __init__(self, responses):
        self.responses = responses

    def get(self, path, **_):
        response = self.responses.get(path)
        if response is None:
            raise ApiError("GET", path, 404, "Not Found")
        return response

    pages = get


def run(author=ALEX, sender=None, draft=False, state="open", head_repo=REPO, head_sha="abc", files=None,
        comments=(), runs=(), comment=None, ready=False, ci_repo=REPO, membership="active", permission="write"):
    sender = sender or author
    github = FakeGitHub({
        f"/repos/{REPO}/pulls/7": {
            "state": state, "draft": draft, "user": author, "base": {"sha": "base"},
            "head": {"sha": head_sha, "ref": "topic", "repo": head_repo and {"full_name": head_repo}},
        },
        f"/repos/{REPO}/pulls/7/files": files or [{"filename": "src/A.kt", "status": "modified", "sha": "1"}],
        f"/repos/{REPO}/issues/7/comments": list(comments),
        f"/repos/{REPO}/actions/runs": {"workflow_runs": list(runs)},
        f"/repos/{REPO}/collaborators/alex/permission": {"permission": permission},
    })
    event = {"repository": {"full_name": REPO, "owner": {"login": "embarrasdf", "type": "Organization"}}}
    if comment:
        event.update(issue={"number": 7, "pull_request": {}}, comment={"body": comment, "user": sender})
        event["issue"]["pull_request"] = {"url": "x"}
        event_name = "issue_comment"
    elif ready:
        event.update(pull_request={"number": 7}, sender=sender)
        event_name = "pull_request"
    else:
        event["workflow_run"] = {
            "id": 99, "head_sha": "abc", "head_repository": {"full_name": ci_repo},
            "pull_requests": [{"number": 7}] if state == "open" else [], "triggering_actor": sender,
        }
        event_name = "workflow_run"
    return decide(
        github=github,
        bot_github=FakeGitHub({"/orgs/embarrasdf/memberships/alex": {"state": membership}}),
        event_name=event_name,
        event=event,
        ci_workflow="CI",
        bot_login=BOT["login"],
    )


class DecideTest(unittest.TestCase):
    def assert_skips(self, reason, **arguments):
        with self.assertRaisesRegex(Skip, reason):
            run(**arguments)

    def test_parses_commands(self):
        self.assertEqual({"dependencies": False, "request": ""}, parse_command("/review"))
        self.assertEqual({"dependencies": False, "request": "look at A.kt\nplease"},
                         parse_command("/review look at A.kt\nplease "))
        self.assertEqual({"dependencies": True, "request": ""}, parse_command("/dependency-review\n"))
        for body in ("/reviewer", "please /review", "/review-this", ""):
            self.assertIsNone(parse_command(body), body)

    def test_reviews_a_persons_pull_request_once(self):
        first = run()
        self.assertEqual("code", first["kind"])
        self.assertEqual("99", first["ci-run-id"])
        comments = [{"user": BOT, "body": f"{MARKERS['code']}\nreview"}]
        self.assert_skips("already reviewed", comments=comments)
        self.assertEqual("again", run(comments=comments, comment="/review again")["request"])

    def test_a_persons_comment_with_the_marker_is_not_a_review(self):
        run(comments=[{"user": ALEX, "body": MARKERS["code"]}])

    def test_reviews_renovate_again_only_when_dependency_files_change(self):
        first = run(author=RENOVATE, files=[lockfile("1")])
        self.assertEqual("dependencies", first["kind"])
        body = f"{MARKERS['dependencies']}\n<!-- fingerprint: {first['fingerprint']} -->"
        comments = [{"user": BOT, "body": body}]
        # A fix the review committed starts CI as embarrasdf-bot, with the same dependency files.
        self.assert_skips("these dependency files", author=RENOVATE, sender=BOT, files=[lockfile("1")],
                          comments=comments)
        run(author=RENOVATE, files=[lockfile("2")], comments=comments)
        self.assert_skips("doesn't change Gradle dependencies", author=RENOVATE)

    def test_dependency_review_of_a_persons_pull_request(self):
        result = run(comment="/dependency-review")
        self.assertEqual("dependencies", result["kind"])
        self.assertEqual("", result["ci-run-id"])

    def test_refuses(self):
        self.assert_skips("alex, who opened #7, isn't authorized", membership="pending")
        self.assert_skips("alex, who opened #7, isn't authorized", permission="read")
        self.assert_skips("mallory, who opened", author=MALLORY)
        self.assert_skips("other", author={"login": "other[bot]", "type": "Bot"})
        self.assert_skips("mallory isn't authorized", comment="/review", sender=MALLORY)
        self.assert_skips("fork", head_repo="mallory/palette")
        self.assert_skips("fork", head_repo=None)
        self.assert_skips("CI run is from a fork", ci_repo="mallory/palette")
        self.assert_skips("isn't for an open pull request", state="closed")
        self.assert_skips("closed", state="closed", comment="/review")
        self.assert_skips("new commits", head_sha="newer")
        self.assert_skips("not a review command", comment="hello")

    def test_drafts_wait_unless_someone_asks(self):
        self.assert_skips("draft", draft=True)
        run(draft=True, comment="/review")

    def test_a_draft_marked_ready_is_reviewed_when_ci_has_finished(self):
        def ci(status, conclusion):
            return [{"id": 5, "name": "CI", "status": status, "conclusion": conclusion}]

        self.assert_skips("didn't run", ready=True)
        self.assert_skips("still running", ready=True, runs=ci("in_progress", None))
        self.assert_skips("didn't run", ready=True, runs=ci("completed", "cancelled"))
        self.assertEqual("5", run(ready=True, runs=ci("completed", "failure"))["ci-run-id"])


if __name__ == "__main__":
    unittest.main()
