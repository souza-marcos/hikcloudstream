"""Release gate checks using a local Git history and a fake CI API."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

CHECK_RELEASE = Path(__file__).resolve().parents[2] / ".github/scripts/check-release.sh"


@pytest.mark.skipif(
    os.name != "posix" or not shutil.which("git") or not shutil.which("bash"),
    reason="release gate requires Git and Bash on a POSIX host",
)
def test_release_gate_requires_ancestry_and_ci_for_the_exact_commit(tmp_path: Path) -> None:
    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
            cwd=tmp_path,
            text=True,
        ).strip()

    git("init", "-b", "main")
    git("commit", "--allow-empty", "-m", "Initial")
    approved = git("rev-parse", "HEAD")
    git("tag", "-a", "v1.0", "-m", "Release")
    git("commit", "--allow-empty", "-m", "Advance main")
    main = git("rev-parse", "HEAD")
    git("switch", "--detach", approved)
    git("commit", "--allow-empty", "-m", "Outside main")
    git("tag", "v2.0")

    fake_gh = tmp_path / "gh"
    fake_gh.write_text(
        '#!/usr/bin/env bash\n'
        'set -euo pipefail\n'
        '[[ " $* " == *" branch=main "* && " $* " == *" event=push "* ]]\n'
        '[[ " $* " == *" head_sha=$EXPECTED_COMMIT "* && " $* " == *" status=success "* ]]\n'
        'printf "%s" "$REPORTED_COMMIT"\n'
    )
    fake_gh.chmod(0o700)
    output = tmp_path / "output"
    env = {
        **os.environ,
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "GITHUB_SHA": main,
        "GITHUB_REPOSITORY": "example/hikcloudstream",
        "GITHUB_OUTPUT": str(output),
        "EXPECTED_COMMIT": approved,
    }

    def check(tag: str, reported_commit: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(CHECK_RELEASE), tag],
            cwd=tmp_path,
            env={**env, "REPORTED_COMMIT": reported_commit},
            capture_output=True,
            text=True,
            check=False,
        )

    assert check("v2.0", approved).returncode != 0
    assert check("v1.0", main).returncode != 0
    assert check("v1.0", "").returncode != 0
    assert not output.exists()
    assert check("v1.0", approved).returncode == 0
    assert output.read_text() == f"commit={approved}\n"
