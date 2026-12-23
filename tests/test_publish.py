"""Meldungen dürfen weder verloren gehen noch doppelt erscheinen (offline)."""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tracker import publish
from tracker.report import split_reports
from tracker.state import State


class FakeGitHub:
    def __init__(self):
        self.issues = []
        self.fail_create = self.fail_list = self.lose_response = False

    def __call__(self, *args, stdin=None):
        if args[0] == "api":
            if self.fail_list:
                raise RuntimeError("HTTP 502")
            return "\n".join(body for _, body in self.issues)
        if args[:2] == ("issue", "create"):
            if self.fail_create:
                raise RuntimeError("HTTP 500")
            self.issues.append((args[args.index("--title") + 1], stdin))
            if self.lose_response:
                raise RuntimeError("Timeout")
            return "https://github.com/x/y/issues/1\n"
        return ""


class PublishTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "seen.json"
        state = State(self.path)
        state.reports = split_reports("Titel", "### Ada\n\n- **heute** Paper\n")
        state.save()
        self.github = FakeGitHub()
        patcher = mock.patch.object(publish, "_gh", self.github)
        patcher.start()
        self.addCleanup(patcher.stop)

    def publish(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return publish.main(["--state", str(self.path)])

    def open_reports(self):
        return len(State.load(self.path).reports)

    def test_success_empties_queue(self):
        self.assertEqual(self.publish(), 0)
        self.assertEqual((len(self.github.issues), self.open_reports()), (1, 0))
        self.assertEqual(self.publish(), 0)
        self.assertEqual(len(self.github.issues), 1)

    def test_failure_keeps_report_for_next_run(self):
        self.github.fail_create = True
        self.assertEqual(self.publish(), 1)
        self.assertEqual(self.open_reports(), 1)
        self.github.fail_create = False
        self.assertEqual(self.publish(), 0)
        self.assertEqual((len(self.github.issues), self.open_reports()), (1, 0))

    def test_created_issue_with_lost_response_is_not_duplicated(self):
        self.github.lose_response = True
        self.assertEqual(self.publish(), 1)
        self.assertEqual(self.publish(), 0)
        self.assertEqual((len(self.github.issues), self.open_reports()), (1, 0))

    def test_nothing_is_created_if_issues_cannot_be_listed(self):
        self.github.fail_list = True
        self.assertEqual(self.publish(), 1)
        self.assertEqual((len(self.github.issues), self.open_reports()), (0, 1))

    def test_oversized_report_is_split_without_loss(self):
        entries = [f"- Paper {n:04d} {'x' * 80}" for n in range(200)]
        reports = split_reports("Titel", "### Ada\n\n" + "\n".join(entries) + "\n", limit=5000)
        self.assertGreater(len(reports), 1)
        self.assertEqual(len({report.id for report in reports}), len(reports))
        text = "\n".join(report.body for report in reports)
        for entry in entries:
            self.assertEqual(text.count(entry), 1)
        for report in reports:
            self.assertLess(len(report.body), 5200)
            self.assertIn("### Ada", report.body)


if __name__ == "__main__":
    unittest.main()
