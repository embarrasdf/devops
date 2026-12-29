"""Fails unless a version is newer than the releases in `git ls-remote --tags` output on stdin."""

import re
import sys

# Semantic Versioning without pre-release or build parts.
VERSION = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", re.ASCII)


def parse_version(text):
    match = VERSION.fullmatch(text)
    return tuple(int(part) for part in match.groups()) if match else None


def read_tags(lines):
    refs = [line.split()[1] for line in lines if line.strip()]
    return [ref.removeprefix("refs/tags/") for ref in refs if not ref.endswith("^{}")]


def why_not_version(version, tags):
    """Returns why `version` can't be released after the releases in `tags`, or None if it can."""
    parsed = parse_version(version)
    if parsed is None:
        return f"'{version}' is not a version such as 0.1.0."
    released = [parse_version(tag.removeprefix("v")) for tag in tags if tag.startswith("v")]
    latest = max((release for release in released if release), default=None)
    if latest and parsed <= latest:
        return f"{version} is not newer than the latest release, {'.'.join(map(str, latest))}."
    return None


if __name__ == "__main__":
    problem = why_not_version(sys.argv[1], read_tags(sys.stdin))
    if problem:
        print(f"::error::{problem}")
        sys.exit(1)
