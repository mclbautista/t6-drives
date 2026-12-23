"""The referee caller workflow (#94): the shared t6-core referee runs on every PR, from main."""

import unittest
from pathlib import Path

import yaml  # type: ignore[import-untyped]

ROOT = Path(__file__).resolve().parent.parent
# The same commit as the trial repo (t6-munki-repo).
PIN = "41e1785b224b8f2d06029e1c977545901af4c44d"


def workflow() -> dict:
    return yaml.safe_load((ROOT / ".github/workflows/referee.yml").read_text(encoding="utf-8"))


class RefereeWorkflowTests(unittest.TestCase):
    def test_runs_from_the_base_branch_on_every_pr_and_on_label_changes(self):
        # PyYAML reads the key `on` as True. No branch or path filter: a required check
        # must always report.
        self.assertEqual(
            workflow()[True],
            {
                "pull_request_target": {
                    "types": ["opened", "synchronize", "reopened", "labeled", "unlabeled"]
                }
            },
        )

    def test_only_calls_the_pinned_referee_with_read_access(self):
        self.assertEqual(workflow()["permissions"], {"contents": "read"})
        # The whole job: no steps of its own, so nothing here checks out or runs PR code.
        self.assertEqual(
            workflow()["jobs"],
            {
                "referee": {
                    "uses": f"mclbautista/t6-core/.github/workflows/referee.yml@{PIN}",
                    "with": {"t6-core-ref": PIN},
                }
            },
        )


if __name__ == "__main__":
    unittest.main()
