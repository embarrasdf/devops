"""Posts an agent's review: comments on lines, a verdict label, and the text of the summary comment.

The agent only wrote files, so what reaches GitHub is decided here, whichever agent it was.
"""

import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from github_api import ApiError, GitHub, annotate, set_output  # noqa: E402

VERDICTS = ("accept", "accept with follow-ups", "update code", "hold", "reject")
LABEL_PREFIX = "deps: "
MAX_COMMENTS = 30
MAX_COMMENT_LENGTH = 6000


def hunk_lines(patch):
    """The new-side line numbers each hunk of a file's patch shows, as a list of sets.

    A comment can only go on those, and a range has to stay within one hunk.
    """
    hunks = []
    line = 0
    for text in (patch or "").split("\n"):
        header = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", text)
        if header:
            line = int(header[1])
            hunks.append(set())
        elif hunks and text.startswith(("+", " ")):
            hunks[-1].add(line)
            line += 1
    return hunks


def is_line(value):
    # True and False are ints too.
    return isinstance(value, int) and not isinstance(value, bool)


def parse_findings(text):
    """The verdict and comments in findings.json, without malformed ones, or None if it isn't JSON."""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict):
        data = {}
    listed = data.get("comments")
    comments = []
    for comment in listed if isinstance(listed, list) else []:
        if not isinstance(comment, dict):
            continue
        path, line, body, start = (comment.get(key) for key in ("path", "line", "body", "start_line"))
        if not (isinstance(path, str) and is_line(line) and isinstance(body, str) and body.strip()):
            continue
        comments.append({
            "path": path,
            "line": line,
            "start_line": start if is_line(start) and start < line else None,
            "body": body[:MAX_COMMENT_LENGTH],
        })
    verdict = data.get("verdict")
    return {"verdict": verdict if verdict in VERDICTS else None, "comments": comments[:MAX_COMMENTS]}


def place_comments(comments, files):
    """Splits comments into ones GitHub will accept on the diff, in its format, and the rest."""
    hunks_by_path = {file["filename"]: hunk_lines(file.get("patch")) for file in files}
    placed = []
    unplaced = []
    for comment in comments:
        hunks = hunks_by_path.get(comment["path"], [])
        hunk = next((lines for lines in hunks if comment["line"] in lines), None)
        if hunk is None:
            unplaced.append(comment)
            continue
        place = {"path": comment["path"], "line": comment["line"], "side": "RIGHT", "body": comment["body"]}
        if comment["start_line"] in hunk:
            place.update(start_line=comment["start_line"], start_side="RIGHT")
        placed.append(place)
    return placed, unplaced


def fence(language, text):
    # Longer than any run of backticks inside, so the text can't close the block.
    ticks = "`" * (max([2, *(len(run) for run in re.findall(r"`+", text))]) + 1)
    return f"{ticks}{language}\n{text}\n{ticks}"


def summarize(review, unplaced, outcome, problems, patch, env):
    """The summary comment. outcome: committed, refused, conflict, or '' when no code changed."""
    parts = [review.strip()]
    if unplaced:
        listed = "\n".join(f"- `{c['path']}:{c['line']}`: {c['body']}" for c in unplaced)
        parts += ["### Comments on other lines", listed]
    if outcome == "committed":
        commit = env["COMMIT"]
        parts.append(
            f"**Committed [{commit[:7]}]({env['REPO_URL']}/commit/{commit})** with the changes above. "
            "CI builds and tests it."
        )
    elif outcome in ("refused", "conflict"):
        reason = "they break the review policy" if outcome == "refused" else "they no longer apply"
        proposed = fence("diff", patch[:30000])
        parts += [
            f"**The changes above weren't committed:** {reason}.",
            fence("text", problems[:4000].strip()),
            f"<details><summary>The proposed changes</summary>\n\n{proposed}\n\n</details>",
        ]
    command = "/dependency-review" if env["KIND"] == "dependencies" else "/review"
    parts.append(
        f"<sub>Reviewed {env['HEAD_SHA'][:7]} by {env['AGENT_NAME']}. [Workflow run]({env['RUN_URL']}). "
        f"Comment `{command}`, optionally with a request, to review again.</sub>\n"
        f"<!-- fingerprint: {env['FINGERPRINT']} -->"
    )
    return "\n\n".join(parts) + "\n"


def set_verdict_label(github, repo, number, verdict):
    label = f"{LABEL_PREFIX}{verdict}"
    labels = f"/repos/{repo}/issues/{number}/labels"
    names = [existing["name"] for existing in github.pages(labels)]
    for name in names:
        if name.startswith(LABEL_PREFIX) and name != label:
            github.request("DELETE", f"{labels}/{quote(name, safe='')}")
    if label not in names:
        github.request("POST", labels, {"labels": [label]})


def read(path):
    file = Path(path) if path else None
    return file.read_text(encoding="utf-8", errors="replace") if file and file.is_file() else ""


def publish(github, env):
    """Posts the comments and label, and returns the summary comment's text by output name."""
    repo = env["GITHUB_REPOSITORY"]
    pull = f"/repos/{repo}/pulls/{env['PR']}"
    review = read(f"{env['REVIEW_DIR']}/review.md")
    if not review.strip():
        raise SystemExit("::error::The review is empty.")
    findings = parse_findings(read(f"{env['REVIEW_DIR']}/findings.json"))
    if findings is None:
        annotate("warning", "findings.json is missing or isn't valid JSON, so there are no comments on lines.")
        findings = {"verdict": None, "comments": []}

    placed, unplaced = place_comments(findings["comments"], github.pages(f"{pull}/files"))
    if placed:
        try:
            # Always a plain comment: an agent's review never approves a pull request or blocks it.
            github.request("POST", f"{pull}/reviews", {
                "commit_id": env["HEAD_SHA"],
                "event": "COMMENT",
                "body": "Comments on specific lines. The summary is in a separate comment.",
                "comments": placed,
            })
        except ApiError as error:
            annotate("warning", f"Commenting on lines failed, so the comments are in the summary: {error}")
            unplaced = findings["comments"]

    if env["KIND"] == "dependencies" and findings["verdict"]:
        set_verdict_label(github, repo, env["PR"], findings["verdict"])

    problems = read(env["PROBLEMS"])
    patch = read(f"{env['REVIEW_DIR']}/changes.patch")
    bodies = {"body": summarize(review, unplaced, env["OUTCOME"], problems, patch, env)}
    if env["OUTCOME"] == "committed":
        # The push comes after the comment, and this replaces it if the push fails.
        bodies["unpushed-body"] = summarize(review, unplaced, "conflict", problems, patch, env)
    return bodies


def main():
    for name, body in publish(GitHub(os.environ["GITHUB_TOKEN"]), os.environ).items():
        file = Path(os.environ["RUNNER_TEMP"]) / f"review-{name}.md"
        file.write_text(body, encoding="utf-8")
        set_output(name, file)


if __name__ == "__main__":
    main()
