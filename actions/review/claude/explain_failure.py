"""Says why Claude couldn't start, which claude-code-action leaves out of the log.

Only speaks up when nothing was spent. Then the result is an error from the API or the sign-in, and
not something Claude wrote after reading the pull request.
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from github_api import annotate  # noqa: E402


def startup_error(text):
    """The error in the action's execution file, or None if Claude got as far as replying."""
    try:
        messages = json.loads(text)
    except ValueError:
        return None
    results = [m for m in messages if isinstance(m, dict) and m.get("type") == "result"]
    if not results:
        return None
    last = results[-1]
    if not last.get("is_error") or last.get("total_cost_usd"):
        return None
    return str(last.get("result") or last.get("errors") or "no reason given")[:1000]


def main():
    file = Path(os.environ["RUNNER_TEMP"]) / "claude-execution-output.json"
    error = startup_error(file.read_text(encoding="utf-8")) if file.is_file() else None
    if error:
        annotate("error", f"Claude couldn't start: {error}")


if __name__ == "__main__":
    main()
