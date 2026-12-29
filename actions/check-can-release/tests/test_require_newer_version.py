import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import require_newer_version  # noqa: E402


class RequireNewerVersionTest(unittest.TestCase):
    def test_accepts_the_first_and_newer_versions(self):
        self.assertIsNone(require_newer_version.why_not_version("0.1.0", []))
        self.assertIsNone(require_newer_version.why_not_version("0.10.0", ["v0.9.3", "v0.2.0"]))
        self.assertIsNone(require_newer_version.why_not_version("1.0.0", ["v0.9.3", "vnext", "9.0.0"]))

    def test_refuses_released_and_older_versions(self):
        for version in ("0.9.3", "0.9.2", "0.10.0"):
            problem = require_newer_version.why_not_version(version, ["v0.9.3", "v0.10.0"])
            self.assertIn("latest release, 0.10.0", problem)

    def test_refuses_anything_that_is_not_a_plain_version(self):
        for version in ("", "v0.1.0", "0.1", "0.1.0-rc1", "01.0.0", "0.1.0\n", "latest", "0.1.0;id"):
            self.assertIn("not a version", require_newer_version.why_not_version(version, []), version)

    def test_reads_tags_once(self):
        lines = ["abc\trefs/tags/v0.1.0\n", "def\trefs/tags/v0.1.0^{}\n", "\n"]
        self.assertEqual(["v0.1.0"], require_newer_version.read_tags(lines))


if __name__ == "__main__":
    unittest.main()
