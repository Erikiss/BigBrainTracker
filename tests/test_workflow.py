"""Workflow-Regeln und Commit-Skript gegen ein lokales Git-Remote (offline)."""

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / ".github" / "scripts" / "commit-state.sh"


class WorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        text = (ROOT / ".github/workflows/daily-check.yml").read_text(encoding="utf-8")
        workflow = yaml.safe_load(text)
        cls.triggers = workflow[True]  # YAML 1.1 liest "on" als Wahrheitswert
        cls.concurrency = workflow["concurrency"]
        cls.steps = workflow["jobs"]["check"]["steps"]
        cls.by_id = {step["id"]: step for step in cls.steps if "id" in step}

    def test_three_distinct_local_times_away_from_the_full_hour(self):
        minutes = []
        for entry in self.triggers["schedule"]:
            self.assertEqual(entry["timezone"], "Europe/Berlin")
            match = re.fullmatch(r"(\d+) (\d+) \* \* \*", entry["cron"])
            minute, hour = map(int, match.groups())
            self.assertNotIn(minute, (0, 30))
            self.assertNotEqual(hour, 2)  # Stunde der Zeitumstellung
            minutes.append(hour * 60 + minute)
        self.assertEqual(len(minutes), 3)
        minutes.sort()
        self.assertTrue(all(b - a >= 180 for a, b in zip(minutes, minutes[1:])))

    def test_runs_are_serialised_and_start_from_current_branch(self):
        self.assertIs(self.concurrency["cancel-in-progress"], False)
        self.assertEqual(self.steps[0]["with"]["ref"], "${{ github.ref_name }}")

    def test_state_is_committed_before_issues_even_after_failure(self):
        order = [step.get("id") for step in self.steps]
        self.assertLess(order.index("track"), order.index("persist"))
        self.assertLess(order.index("persist"), order.index("publish"))
        self.assertIn("always()", self.by_id["persist"]["if"])
        self.assertIn("steps.persist.outcome == 'success'", self.by_id["publish"]["if"])
        self.assertIn("always()", self.steps[-1]["if"])
        self.assertNotIn("continue-on-error", self.by_id["track"])


@unittest.skipUnless(shutil.which("git") and shutil.which("bash"), "git/bash fehlt")
class CommitScriptTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.env = {
            **os.environ, "GITHUB_REF_NAME": "main", "RETRY_SLEEP": "0",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.org",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.org",
        }
        self.git(self.tmp, "init", "-q", "--bare", "-b", "main", "remote.git")
        self.runner = self.clone("runner")
        self.git(self.runner, "checkout", "-q", "-b", "main")
        self.write(self.runner, "data/seen.json", "alt\n")
        self.write(self.runner, "researchers.yaml", "a\n")
        self.push(self.runner)

    def git(self, cwd, *args):
        return subprocess.run(["git", *args], cwd=cwd, env=self.env, check=True,
                              capture_output=True, text=True).stdout

    def clone(self, name):
        self.git(self.tmp, "clone", "-q", "remote.git", name)
        return self.tmp / name

    @staticmethod
    def write(repo, name, text):
        path = repo / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def push(self, repo):
        self.git(repo, "add", "-A")
        self.git(repo, "commit", "-qm", "x")
        self.git(repo, "push", "-q", "origin", "HEAD:main")

    def commit_state(self):
        return subprocess.run(["bash", str(SCRIPT), "chore: Test"], cwd=self.runner,
                              env=self.env, capture_output=True, text=True).returncode

    def remote(self, name):
        return self.git(self.tmp / "remote.git", "show", f"main:{name}")

    def test_push_keeps_concurrent_config_edit(self):
        other = self.clone("other")
        self.write(other, "researchers.yaml", "a\nb\n")
        self.push(other)
        self.write(self.runner, "data/seen.json", "neu\n")
        self.assertEqual(self.commit_state(), 0)
        self.assertEqual(self.remote("data/seen.json"), "neu\n")
        self.assertEqual(self.remote("researchers.yaml"), "a\nb\n")

    def test_without_changes_nothing_is_committed(self):
        self.assertEqual(self.commit_state(), 0)
        self.assertEqual(self.git(self.tmp / "remote.git", "rev-list", "--count", "main"), "1\n")

    def test_conflicting_state_fails_visibly_and_overwrites_nothing(self):
        other = self.clone("other")
        self.write(other, "data/seen.json", "fremd\n")
        self.push(other)
        self.write(self.runner, "data/seen.json", "neu\n")
        self.assertEqual(self.commit_state(), 1)
        self.assertEqual(self.remote("data/seen.json"), "fremd\n")


if __name__ == "__main__":
    unittest.main()
