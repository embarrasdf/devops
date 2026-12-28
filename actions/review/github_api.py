"""The little of GitHub's REST API that the review scripts need, with only the standard library."""

import json
import os
import secrets
import urllib.error
import urllib.parse
import urllib.request


class ApiError(Exception):
    def __init__(self, method, path, status, message):
        super().__init__(f"{method} {path} failed with {status}: {message}")
        self.status = status


class GitHub:
    """Calls the API with one token. Paths start after the API's address, such as /repos/o/r."""

    def __init__(self, token, url=None):
        self.token = token
        self.url = url or os.environ.get("GITHUB_API_URL", "https://api.github.com")

    def request(self, method, path, body=None, **query):
        address = f"{self.url}{path}"
        if query:
            address += f"?{urllib.parse.urlencode(query)}"
        request = urllib.request.Request(
            address,
            method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "Content-Type": "application/json",
                "User-Agent": "embarrasdf-review",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                text = response.read()
        except urllib.error.HTTPError as error:
            message = error.read().decode(errors="replace")[:500]
            raise ApiError(method, path, error.code, message) from None
        return json.loads(text) if text else None

    def get(self, path, **query):
        return self.request("GET", path, **query)

    def pages(self, path, key=None, **query):
        """Every item of a list, across its pages. key names the list when it's inside an object."""
        items = []
        page = 1
        while True:
            data = self.get(path, **query, per_page=100, page=page)
            batch = data[key] if key else data
            items += batch
            if len(batch) < 100:
                return items
            page += 1


def set_output(name, value):
    """Sets a step output. The delimiter is random, so no value can end early and set another."""
    delimiter = f"end-{secrets.token_hex(16)}"
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as file:
        file.write(f"{name}<<{delimiter}\n{value}\n{delimiter}\n")


def annotate(level, message):
    """Shows a notice, warning or error on the workflow run."""
    escaped = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    print(f"::{level}::{escaped}")
