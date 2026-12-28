import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from github_api import ApiError, GitHub, set_output  # noqa: E402


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        address = urlparse(self.path)
        if address.path != "/items":
            self.respond(404, {"message": "Not Found"})
            return
        page = int(parse_qs(address.query)["page"][0])
        self.respond(200, {"items": list(range(250))[(page - 1) * 100:page * 100]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.respond(201, {"body": body, "authorization": self.headers["Authorization"]})

    def do_DELETE(self):
        self.send_response(204)
        self.end_headers()

    def respond(self, status, data):
        self.send_response(status)
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())

    def log_message(self, *_):
        pass


class GitHubTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.github = GitHub("token", f"http://127.0.0.1:{cls.server.server_port}")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_reads_every_page(self):
        self.assertEqual(list(range(250)), self.github.pages("/items", key="items"))

    def test_sends_json_with_the_token(self):
        response = self.github.request("POST", "/items", {"é": 1})
        self.assertEqual({"body": {"é": 1}, "authorization": "Bearer token"}, response)

    def test_accepts_an_empty_response(self):
        self.assertIsNone(self.github.request("DELETE", "/items"))

    def test_reports_errors(self):
        with self.assertRaises(ApiError) as raised:
            self.github.get("/missing")
        self.assertEqual(404, raised.exception.status)

    def test_a_value_cannot_set_another_output(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory, "output")
            with mock.patch.dict(os.environ, GITHUB_OUTPUT=str(file)):
                set_output("request", "a\nrun=true")
            first, *value, last = file.read_text().splitlines()
        self.assertEqual("request<<" + last, first)
        self.assertEqual(["a", "run=true"], value)


if __name__ == "__main__":
    unittest.main()
