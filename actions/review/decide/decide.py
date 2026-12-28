"""Decides whether to review a pull request, and which kind of review it gets.

The header of .github/workflows/review.yml has the rules. Runs no agent. Reads the event that
started the run, and sets the step's outputs.
"""

import hashlib
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from github_api import ApiError, GitHub, annotate, set_output  # noqa: E402

MARKERS = {
    "code": "<!-- embarrasdf-code-review -->",
    "dependencies": "<!-- embarrasdf-dependency-review -->",
}
DEPENDENCY_FILE = re.compile(
    r"(^|/)((buildscript-)?gradle\.lockfile|libs\.versions\.toml|gradle-wrapper\.properties)\Z"
)
COMMAND = re.compile(r"/(review|dependency-review)(?:\s+(.*))?\Z", re.DOTALL)
RENOVATE = "renovate[bot]"


class Skip(Exception):
    """There's no review, and the message says why."""


def parse_command(body):
    """The kind and request of a review comment, or None when it's another comment."""
    match = COMMAND.match(body.strip())
    if not match:
        return None
    return {"dependencies": match[1] == "dependency-review", "request": (match[2] or "").strip()}


def is_bot(user, login):
    return user["type"] == "Bot" and user["login"] == login


def is_authorized(github, bot_github, event, user):
    """Whether user is an active member of the organization with write access, or the repo's owner."""
    if user["type"] == "Bot":
        return False
    repository = event["repository"]
    owner = repository["owner"]
    if owner["type"] != "Organization":
        return user["login"] == owner["login"]
    login = quote(user["login"], safe="")
    try:
        membership = bot_github.get(f"/orgs/{owner['login']}/memberships/{login}")
    except ApiError as error:
        if error.status == 404:
            return False
        raise
    if membership["state"] != "active":
        return False
    access = github.get(f"/repos/{repository['full_name']}/collaborators/{login}/permission")
    return access["permission"] in ("admin", "write")


def read_event(event_name, event):
    """The pull request's number, who started the review, and their command if it was a comment."""
    if event_name == "workflow_run":
        # GitHub lists only this repository's open pull requests, so none for a fork's run.
        pull_requests = event["workflow_run"]["pull_requests"]
        if not pull_requests:
            raise Skip("the CI run isn't for an open pull request from this repository")
        return pull_requests[0]["number"], event["workflow_run"]["triggering_actor"], None
    if event_name == "pull_request":
        return event["pull_request"]["number"], event["sender"], None
    if event_name == "issue_comment":
        if not event["issue"].get("pull_request"):
            raise Skip("the comment is not on a pull request")
        command = parse_command(event["comment"]["body"])
        if not command:
            raise Skip("the comment is not a review command")
        return event["issue"]["number"], event["comment"]["user"], command
    raise Skip(f"{event_name} events aren't supported")


def find_ci_run(github, repo, sha, ci_workflow, command):
    """ID of CI's latest run on the commit, or '' when a comment asked for a review without one."""
    runs = github.get(
        f"/repos/{repo}/actions/runs", head_sha=sha, event="pull_request", per_page=50
    )["workflow_runs"]
    run = next((r for r in runs if r["name"] == ci_workflow and r["conclusion"] != "cancelled"), None)
    if not command:
        if not run:
            raise Skip(f"{ci_workflow} didn't run on {sha}")
        if run["status"] != "completed":
            raise Skip(f"{ci_workflow} is still running, and a review follows it")
    return str(run["id"]) if run else ""


def decide(github, bot_github, event_name, event, ci_workflow, bot_login):
    """The outputs of a review to do. Raises Skip when there's none."""
    number, requester, command = read_event(event_name, event)
    repo = event["repository"]["full_name"]

    pr = github.get(f"/repos/{repo}/pulls/{number}")
    author = pr["user"]
    sha = pr["head"]["sha"]
    if pr["state"] != "open":
        raise Skip(f"#{number} is {pr['state']}")
    if (pr["head"]["repo"] or {}).get("full_name") != repo:
        raise Skip(f"#{number} is from a fork")
    if pr["draft"] and not command:
        raise Skip(f"#{number} is a draft")
    from_renovate = is_bot(author, RENOVATE)
    if not from_renovate and not is_authorized(github, bot_github, event, author):
        raise Skip(f"{author['login']}, who opened #{number}, isn't authorized")
    trusted_bot = is_bot(requester, RENOVATE) or is_bot(requester, bot_login)
    if not trusted_bot and not is_authorized(github, bot_github, event, requester):
        raise Skip(f"{requester['login']} isn't authorized")

    if event_name == "workflow_run":
        ci_run = event["workflow_run"]
        if ci_run["head_repository"]["full_name"] != repo:
            raise Skip("the CI run is from a fork")
        if ci_run["head_sha"] != sha:
            raise Skip(f"#{number} has new commits since that CI run started")
        ci_run_id = str(ci_run["id"])
    else:
        ci_run_id = find_ci_run(github, repo, sha, ci_workflow, command)

    kind = "dependencies" if from_renovate or (command and command["dependencies"]) else "code"
    files = github.pages(f"/repos/{repo}/pulls/{number}/files")
    dependency_files = sorted(
        f"{file['filename']}:{file['status']}:{file['sha']}"
        for file in files
        if DEPENDENCY_FILE.search(file["filename"])
    )
    if kind == "dependencies" and not command and not dependency_files:
        raise Skip(f"#{number} doesn't change Gradle dependencies")
    fingerprint = hashlib.sha256("\n".join(dependency_files).encode()).hexdigest()[:16]

    if not command:
        comments = github.pages(f"/repos/{repo}/issues/{number}/comments")
        previous = next(
            (c["body"] for c in comments if c["user"]["type"] == "Bot" and MARKERS[kind] in c["body"]), None
        )
        if previous and kind == "code":
            raise Skip(f"#{number} was already reviewed; comment /review for another")
        if previous and f"<!-- fingerprint: {fingerprint} -->" in previous:
            raise Skip(f"#{number} was already reviewed with these dependency files")

    return {
        "pr": str(number),
        "kind": kind,
        "marker": MARKERS[kind],
        "head-sha": sha,
        "head-ref": pr["head"]["ref"],
        "base-sha": pr["base"]["sha"],
        "ci-run-id": ci_run_id,
        "fingerprint": fingerprint,
        "request": command["request"] if command else "",
        "requester": requester["login"],
    }


def main():
    env = os.environ
    try:
        outputs = decide(
            github=GitHub(env["GITHUB_TOKEN"]),
            bot_github=GitHub(env["BOT_TOKEN"]),
            event_name=env["GITHUB_EVENT_NAME"],
            event=json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8")),
            ci_workflow=env["CI_WORKFLOW"],
            bot_login=env["BOT_LOGIN"],
        )
    except Skip as reason:
        set_output("run", "false")
        annotate("notice", f"No review: {reason}.")
        return
    set_output("run", "true")
    for name, value in outputs.items():
        set_output(name, value)
    with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write(
            f"Reviewing #{outputs['pr']} ({outputs['kind']}) at {outputs['head-sha']}, "
            f"started by {outputs['requester']}.\n"
        )


if __name__ == "__main__":
    main()
