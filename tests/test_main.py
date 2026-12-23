import datetime as dt
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from tracker.__main__ import main
from tracker.http import RateLimitError, SourcePausedError
from tracker.model import Publication
from tracker.state import State

CONFIG = """\
researchers:
  - name: Jane Doe
    categories: [testing]
"""


def _publication(pid, title, days_ago=1):
    return Publication(
        source="arxiv",
        pid=pid,
        title=title,
        url=f"https://arxiv.org/abs/{pid.split(':', 1)[1]}",
        published=dt.date.today() - dt.timedelta(days=days_ago),
        authors=["Jane Doe"],
        categories=["cs.LG"],
    )


class MainTests(unittest.TestCase):
    def _argv(self, tmp: Path) -> list[str]:
        return [
            "--config", str(tmp / "researchers.yaml"),
            "--state", str(tmp / "data" / "seen.json"),
            "--report", str(tmp / "report.md"),
            "--title-file", str(tmp / "report_title.txt"),
            "--latest", str(tmp / "LATEST.md"),
        ]

    def test_first_run_reports_second_run_is_quiet(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            (tmp / "researchers.yaml").write_text(CONFIG, encoding="utf-8")

            fresh = [
                _publication("arxiv:2507.11111", "Erste Arbeit"),
                _publication("arxiv:2507.22222", "Zweite Arbeit", days_ago=2),
            ]
            with mock.patch("tracker.arxiv.fetch", return_value=fresh), \
                    mock.patch("tracker.openalex.fetch", return_value=[]):
                exit_code = main(self._argv(tmp))

            self.assertEqual(exit_code, 0)
            report = (tmp / "report.md").read_text(encoding="utf-8")
            self.assertIn("Jane Doe", report)
            self.assertIn("Erste Arbeit", report)
            self.assertIn("(2)", (tmp / "report_title.txt").read_text(encoding="utf-8"))
            self.assertTrue((tmp / "LATEST.md").exists())
            self.assertTrue((tmp / "data" / "seen.json").exists())

            # Zweiter Lauf: gleiche Ergebnisse -> nichts Neues, kein Report
            (tmp / "report.md").unlink()
            with mock.patch("tracker.arxiv.fetch", return_value=fresh), \
                    mock.patch("tracker.openalex.fetch", return_value=[]):
                exit_code = main(self._argv(tmp))
            self.assertEqual(exit_code, 0)
            self.assertFalse((tmp / "report.md").exists())

    def test_cross_source_title_dedup(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            (tmp / "researchers.yaml").write_text(CONFIG, encoding="utf-8")

            arxiv_pub = _publication("arxiv:2507.33333", "Gleiche Arbeit")
            openalex_pub = Publication(
                source="openalex",
                pid="doi:10.1000/abc",
                title="Gleiche  Arbeit",
                url="https://doi.org/10.1000/abc",
                published=dt.date.today(),
                authors=["Jane Doe"],
                venue="Some Journal",
            )
            with mock.patch("tracker.arxiv.fetch", return_value=[arxiv_pub]), \
                    mock.patch("tracker.openalex.fetch", return_value=[openalex_pub]):
                exit_code = main(self._argv(tmp))

            self.assertEqual(exit_code, 0)
            title = (tmp / "report_title.txt").read_text(encoding="utf-8")
            self.assertIn("(1)", title)

    def test_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            (tmp / "researchers.yaml").write_text(CONFIG, encoding="utf-8")
            with mock.patch("tracker.arxiv.fetch", return_value=[_publication("arxiv:2507.44444", "X")]), \
                    mock.patch("tracker.openalex.fetch", return_value=[]):
                exit_code = main(self._argv(tmp) + ["--dry-run"])
            self.assertEqual(exit_code, 0)
            self.assertFalse((tmp / "report.md").exists())
            self.assertFalse((tmp / "data" / "seen.json").exists())

    def test_shared_paper_reported_once_but_seen_for_both_authors(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            (tmp / "researchers.yaml").write_text(
                "researchers:\n  - name: Jane Doe\n  - name: John Doe\n",
                encoding="utf-8",
            )
            shared = _publication("arxiv:2611.07071", "Gemeinsame Arbeit")
            shared.authors = ["Jane Doe", "John Doe"]
            output = io.StringIO()
            with mock.patch("tracker.arxiv.fetch", return_value=[shared]), \
                    mock.patch("tracker.openalex.fetch", return_value=[]), \
                    redirect_stdout(output):
                exit_code = main(self._argv(tmp))

            self.assertEqual(exit_code, 0)
            for filename in ("report.md", "LATEST.md"):
                report = (tmp / filename).read_text(encoding="utf-8")
                self.assertEqual(report.count("[Gemeinsame Arbeit]"), 1)
                self.assertIn("### Jane Doe", report)
                self.assertNotIn("### John Doe", report)
            self.assertIn("(1)", (tmp / "report_title.txt").read_text())
            self.assertIn("Fertig: 1 neue Publikation(en)", output.getvalue())
            state = State.load(tmp / "data" / "seen.json")
            for name in shared.authors:
                self.assertTrue(state.is_seen(name, shared), name)

            latest = (tmp / "LATEST.md").read_text(encoding="utf-8")
            (tmp / "report.md").unlink()
            with mock.patch("tracker.arxiv.fetch", return_value=[shared]), \
                    mock.patch("tracker.openalex.fetch", return_value=[]):
                exit_code = main(self._argv(tmp))
            self.assertEqual(exit_code, 0)
            self.assertFalse((tmp / "report.md").exists())
            self.assertEqual((tmp / "LATEST.md").read_text(encoding="utf-8"), latest)

    def test_dry_run_deduplicates_shared_paper_without_writing_state(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            (tmp / "researchers.yaml").write_text(
                "researchers:\n  - name: Jane Doe\n  - name: John Doe\n",
                encoding="utf-8",
            )
            shared = _publication("arxiv:2611.07071", "Gemeinsame Arbeit")
            output = io.StringIO()
            with mock.patch("tracker.arxiv.fetch", return_value=[shared]), \
                    mock.patch("tracker.openalex.fetch", return_value=[]), \
                    redirect_stdout(output):
                exit_code = main(self._argv(tmp) + ["--dry-run"])

            self.assertEqual(exit_code, 0)
            self.assertEqual(output.getvalue().count("[Gemeinsame Arbeit]"), 1)
            self.assertIn("Neue Publikationen (1)", output.getvalue())
            self.assertIn("Fertig: 1 neue Publikation(en)", output.getvalue())
            for path in ("report.md", "report_title.txt", "LATEST.md", "data/seen.json"):
                self.assertFalse((tmp / path).exists(), path)

    def test_all_sources_failing_marks_run_red(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            (tmp / "researchers.yaml").write_text(CONFIG, encoding="utf-8")
            boom = RuntimeError("API kaputt")
            with mock.patch("tracker.arxiv.fetch", side_effect=boom), \
                    mock.patch("tracker.openalex.fetch", side_effect=boom):
                exit_code = main(self._argv(tmp))
            self.assertEqual(exit_code, 1)

    def test_partial_source_failure_marks_run_incomplete(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            (tmp / "researchers.yaml").write_text(CONFIG, encoding="utf-8")
            with mock.patch("tracker.arxiv.fetch", side_effect=RuntimeError("HTTP 429")), \
                    mock.patch("tracker.openalex.fetch", return_value=[]):
                exit_code = main(self._argv(tmp))
            # Rot, aber der Fortschritt samt Zweitversuch ist gespeichert.
            self.assertEqual(exit_code, 1)
            state = State.load(tmp / "data" / "seen.json")
            self.assertEqual(state.retry, {"arxiv": ["Jane Doe"]})

    def test_rate_limit_saves_partial_results_and_resumes_source_next_run(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            (tmp / "researchers.yaml").write_text(
                "researchers:\n  - name: Jane Doe\n  - name: John Doe\n",
                encoding="utf-8",
            )
            jane_publication = _publication("arxiv:2507.55555", "Jane Paper")
            john_publication = _publication("arxiv:2507.66666", "John Paper")
            with mock.patch(
                "tracker.arxiv.fetch",
                side_effect=[[jane_publication], RateLimitError("HTTP 429")],
            ) as arxiv_fetch, mock.patch(
                "tracker.openalex.fetch", return_value=[]
            ) as openalex_fetch:
                exit_code = main(self._argv(tmp))

            self.assertEqual(exit_code, 0)
            self.assertEqual(arxiv_fetch.call_count, 2)
            self.assertEqual(openalex_fetch.call_count, 2)
            report = (tmp / "report.md").read_text(encoding="utf-8")
            self.assertIn("Jane Paper", report)
            self.assertIn("Teilweise Abfrage", report)
            state = State.load(tmp / "data" / "seen.json")
            self.assertTrue(state.is_seen("Jane Doe", jane_publication))
            # John wurde nicht abgefragt -> genau dort geht es weiter.
            self.assertEqual(state.scan_cursors, {"arxiv": "John Doe"})

            with mock.patch(
                "tracker.arxiv.fetch",
                side_effect=lambda person, cutoff: (
                    [john_publication] if person.name == "John Doe" else []
                ),
            ) as resumed_fetch, mock.patch("tracker.openalex.fetch", return_value=[]):
                exit_code = main(self._argv(tmp) + ["--ignore-pause"])

            self.assertEqual(exit_code, 0)
            self.assertEqual(
                [call.args[0].name for call in resumed_fetch.call_args_list],
                ["John Doe", "Jane Doe"],
            )
            resumed_state = State.load(tmp / "data" / "seen.json")
            self.assertTrue(resumed_state.is_seen("John Doe", john_publication))
            self.assertEqual(resumed_state.scan_cursors, {})

    def test_forbidden_source_saves_partial_results_and_resumes_later(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            (tmp / "researchers.yaml").write_text(
                "researchers:\n  - name: Jane Doe\n  - name: John Doe\n",
                encoding="utf-8",
            )
            jane_publication = _publication("arxiv:2507.77777", "Jane Paper")
            with mock.patch(
                "tracker.arxiv.fetch",
                side_effect=[[jane_publication], SourcePausedError("HTTP 403")],
            ) as arxiv_fetch, mock.patch(
                "tracker.openalex.fetch", return_value=[]
            ):
                exit_code = main(self._argv(tmp))

            self.assertEqual(exit_code, 0)
            self.assertEqual(arxiv_fetch.call_count, 2)
            self.assertIn("Jane Paper", (tmp / "report.md").read_text(encoding="utf-8"))
            state = State.load(tmp / "data" / "seen.json")
            self.assertTrue(state.is_seen("Jane Doe", jane_publication))
            # 403 kann an der Abfrage liegen: Zweitversuch statt Blockade.
            self.assertEqual(state.retry, {"arxiv": ["John Doe"]})
            self.assertEqual(state.scan_cursors, {})


if __name__ == "__main__":
    unittest.main()
