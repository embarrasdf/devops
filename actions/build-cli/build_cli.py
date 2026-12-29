"""Builds a Kotlin/Native CLI for some targets and packs each executable into an archive.

Run it at the root of the repo: build_cli.py <cli-dir> <cli-name> "<target> <target>" <archives-dir>
"""

import re
import subprocess
import sys
import tarfile
from pathlib import Path


def link_task(cli_dir, target):
    """Returns the Gradle task that links the release executable, such as :app:cli:linkReleaseExecutableLinuxX64."""
    return f":{cli_dir.replace('/', ':')}:linkReleaseExecutable{target[0].upper()}{target[1:]}"


def platform_name(target):
    """Returns a Kotlin target's name for people, such as linux-x64 for linuxX64."""
    return re.sub(r"[A-Z]", lambda capital: f"-{capital.group().lower()}", target)


def pack(executable, name, archive):
    """Leaves out the builder's user and Kotlin's .kexe extension."""
    def as_released(entry):
        entry.mode = 0o755
        entry.uid = entry.gid = 0
        entry.uname = entry.gname = ""
        return entry

    archive.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "w:gz") as files:
        files.add(executable, arcname=name, filter=as_released)


def main(cli_dir, cli_name, targets, archives_dir):
    cli_dir = cli_dir.strip("/")
    targets = targets.split()
    if not targets:
        sys.exit("::error::No targets to build.")
    build = subprocess.run(["./gradlew", *(link_task(cli_dir, target) for target in targets)])
    if build.returncode != 0:
        sys.exit(build.returncode)
    for target in targets:
        pack(
            executable=Path(cli_dir, "build/bin", target, "releaseExecutable", f"{cli_name}.kexe"),
            name=cli_name,
            archive=Path(archives_dir, f"{cli_name}-{platform_name(target)}.tar.gz"),
        )


if __name__ == "__main__":
    main(*sys.argv[1:])
