"""Writes the agent's inputs that come from GitHub to .review/, and its prompt."""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from github_api import GitHub  # noqa: E402

PROMPT = """\
Review the pull request described in .review/pull-request.json.

Read .review/harness/ci/review/instructions/common.md, then
.review/harness/ci/review/instructions/{kind}.md, and follow them.
"""


def describe_ci(github, repo, run_id):
    run = github.get(f"/repos/{repo}/actions/runs/{run_id}")
    jobs = github.pages(f"/repos/{repo}/actions/runs/{run_id}/jobs", key="jobs")
    # Jobs still running, such as this review's own, have no conclusion yet.
    return {
        "url": run["html_url"],
        "jobs": [{name: job[name] for name in ("name", "status", "conclusion")} for job in jobs],
    }


def prepare(github, repo, number, kind, merge_base, head_sha, ci_run_id, request, output):
    pr = github.get(f"/repos/{repo}/pulls/{number}")
    description = {
        "repository": repo,
        "number": pr["number"],
        "url": pr["html_url"],
        "title": pr["title"],
        "author": pr["user"]["login"],
        "body": pr["body"],
        "base": pr["base"]["ref"],
        "base_sha": merge_base,
        "head_sha": head_sha,
        "ci": describe_ci(github, repo, ci_run_id) if ci_run_id else None,
    }
    (output / "pull-request.json").write_text(
        json.dumps(description, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    if request:
        (output / "request.md").write_text(f"{request}\n", encoding="utf-8")
    (output / "prompt.md").write_text(PROMPT.format(kind=kind), encoding="utf-8")


def main():
    env = os.environ
    prepare(
        github=GitHub(env["GITHUB_TOKEN"]),
        repo=env["GITHUB_REPOSITORY"],
        number=env["PR"],
        kind=env["KIND"],
        merge_base=env["MERGE_BASE"],
        head_sha=env["HEAD_SHA"],
        ci_run_id=env["CI_RUN_ID"],
        request=env["REQUEST"],
        output=Path(".review"),
    )


if __name__ == "__main__":
    main()
