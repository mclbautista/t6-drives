"""CI workflow guards: the macOS helper check must be safe to require in a ruleset."""

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

WORKFLOW = (Path(__file__).resolve().parent.parent / ".github/workflows/ci.yml").read_text()


def filter_script() -> str:
    match = re.search(
        r"- id: filter\n(?:\s+env:\n(?:\s+\w+: .*\n)+)?\s+run: \|\n((?:      .*\n|\n)+)", WORKFLOW
    )
    assert match, "change-detection step not found"
    return match.group(1)


def run_filter(cwd: str, event: str = "pull_request", base: str = "main") -> str:
    output = Path(cwd) / "out"
    output.touch()
    env = {
        **os.environ,
        "EVENT_NAME": event,
        "BASE_REF": base,
        "GITHUB_OUTPUT": str(output),
    }
    subprocess.run(["bash", "-e", "-c", filter_script()], cwd=cwd, env=env, check=True)
    return output.read_text().strip()


def git(cwd: str, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


class ChangeDetectionTests(unittest.TestCase):
    def make_repo(self, root: str, changed: str) -> str:
        origin = os.path.join(root, "origin")
        work = os.path.join(root, "work")
        os.makedirs(origin)
        git(origin, "init", "-b", "main")
        Path(origin, "README.md").write_text("x")
        git(origin, "add", ".")
        git(origin, "commit", "-m", "base")
        git(root, "clone", origin, "work")
        git(work, "checkout", "-b", "topic")
        os.makedirs(os.path.dirname(os.path.join(work, changed)) or work, exist_ok=True)
        Path(work, changed).write_text("y")
        git(work, "add", ".")
        git(work, "commit", "-m", "change")
        return work

    def test_diff_failure_runs_the_helper_job(self):
        with tempfile.TemporaryDirectory() as root:
            git(root, "init", "-b", "topic")
            Path(root, "a").write_text("a")
            git(root, "add", ".")
            git(root, "commit", "-m", "a")
            self.assertEqual(run_filter(root), "macos=true")

    def test_unrelated_change_skips_and_helper_change_runs(self):
        with tempfile.TemporaryDirectory() as root:
            work = self.make_repo(root, "docs/notes.md")
            self.assertEqual(run_filter(work), "macos=false")
        with tempfile.TemporaryDirectory() as root:
            work = self.make_repo(root, "helper/scan.sh")
            self.assertEqual(run_filter(work), "macos=true")

    def test_non_pull_request_runs_the_helper_job(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(run_filter(root, event="push"), "macos=true")


class WorkflowShapeTests(unittest.TestCase):
    def test_cache_write_denial_does_not_fail_the_container_build(self):
        self.assertRegex(WORKFLOW, r"cache-to: .*ignore-error=true")

    def test_every_pull_request_runs_the_consumer_check(self):
        self.assertIn("      - run: .venv/bin/t6 admin consumer-check .\n", WORKFLOW)

    def test_lint_covers_the_whole_repo(self):
        self.assertIn(".venv/bin/ruff check .\n", WORKFLOW)
        self.assertIn(".venv/bin/ruff format --check .\n", WORKFLOW)
        self.assertNotRegex(WORKFLOW, r"ruff (check|format --check) app\.py")


if __name__ == "__main__":
    unittest.main()
