import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "build_cli.py"

# Stands in for Gradle: records its tasks, and creates the executable of each target.
GRADLEW = """#!/bin/sh
echo "$@" > tasks.txt
for target in linuxX64 linuxArm64; do
  mkdir -p "app/cli/build/bin/$target/releaseExecutable"
  printf '#!/bin/sh\\necho %s\\n' "$target" > "app/cli/build/bin/$target/releaseExecutable/tool.kexe"
done
exit "${GRADLE_EXIT_CODE:-0}"
"""


class BuildCliTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "gradlew").write_text(GRADLEW)
        (self.root / "gradlew").chmod(0o755)

    def build(self, targets, **environment):
        return subprocess.run(
            [sys.executable, "-I", SCRIPT, "app/cli/", "tool", targets, "archives"],
            cwd=self.root, env={**os.environ, **environment}, capture_output=True, text=True,
        )

    def test_packs_a_runnable_executable_for_each_target(self):
        self.assertEqual(0, self.build("linuxX64 linuxArm64").returncode)

        self.assertEqual(
            ":app:cli:linkReleaseExecutableLinuxX64 :app:cli:linkReleaseExecutableLinuxArm64\n",
            (self.root / "tasks.txt").read_text(),
        )
        archives = sorted(path.name for path in (self.root / "archives").iterdir())
        self.assertEqual(["tool-linux-arm64.tar.gz", "tool-linux-x64.tar.gz"], archives)
        subprocess.run(["tar", "-xzf", "archives/tool-linux-x64.tar.gz"], cwd=self.root, check=True)
        output = subprocess.run(["./tool"], cwd=self.root, capture_output=True, text=True, check=True).stdout
        self.assertEqual("linuxX64\n", output)

    def test_fails_when_gradle_does(self):
        self.assertEqual(3, self.build("linuxX64", GRADLE_EXIT_CODE="3").returncode)
        self.assertFalse((self.root / "archives").exists())

    def test_refuses_to_build_nothing(self):
        self.assertIn("No targets", self.build(" ").stderr)


if __name__ == "__main__":
    unittest.main()
