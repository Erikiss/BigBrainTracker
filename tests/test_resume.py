"""Offline-Regressionstests zum Lauf 51224006982 (23.12.2026).

Kein Test berührt das Netz: Die HTTP-Session wird durch ein Skript ersetzt und
Wartezeiten laufen nicht ab.
"""

import contextlib
import datetime as dt
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

from tracker import __main__ as cli
from tracker import arxiv, http, openalex
from tracker.http import RateLimitError, SourcePausedError
from tracker.model import Publication
from tracker.state import State

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 23, 2, 23, 23, tzinfo=UTC)
RETRY_AFTER = 48457


def _publication(name, source="arxiv"):
    return Publication(source, f"{source}:{name}", f"Paper {source} {name}",
                       f"https://example.org/{name}", dt.date.today())


class Harness(unittest.TestCase):
    people = ["Ada A", "Bob B", "Cleo C", "Dan D", "Eve E"]

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.now = NOW
        self._patch(cli, "_utcnow", lambda: self.now)
        self._patch(http._session, "get", mock.Mock(side_effect=AssertionError("Netzzugriff")))
        self._patch(http.time, "sleep", mock.Mock())
        self.write_config(self.people)

    def _patch(self, target, name, value):
        patcher = mock.patch.object(target, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_config(self, people):
        (self.tmp / "researchers.yaml").write_text(
            "researchers:\n" + "".join(f"  - name: {name}\n" for name in people),
            encoding="utf-8")

    @property
    def state_path(self):
        return self.tmp / "seen.json"

    def state(self):
        return State.load(self.state_path)

    def seed(self, **cursors):
        State(self.state_path, scan_cursors=cursors).save()

    def run_tracker(self, *extra, arxiv_fetch=None, openalex_fetch=None):
        """Gibt (Exit-Code, arXiv-Namen, OpenAlex-Namen) zurück."""
        calls = {"arxiv": [], "openalex": []}

        def wrap(source, script):
            def fetch(person, cutoff):
                calls[source].append(person.name)
                outcome = script(person.name) if script else []
                if isinstance(outcome, BaseException):
                    raise outcome
                return outcome
            return fetch

        with mock.patch.object(arxiv, "fetch", wrap("arxiv", arxiv_fetch)), \
                mock.patch.object(openalex, "fetch", wrap("openalex", openalex_fetch)), \
                contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            try:
                code = cli.main([
                    "--config", str(self.tmp / "researchers.yaml"),
                    "--state", str(self.state_path),
                    "--report", str(self.tmp / "report.md"),
                    "--title-file", str(self.tmp / "title.txt"),
                    "--latest", str(self.tmp / "LATEST.md"), *extra])
            finally:
                self.output = out.getvalue() + err.getvalue()
        return code, calls["arxiv"], calls["openalex"]


class IncidentTests(Harness):
    """Ein arXiv-Timeout machte den Lauf rot, danach pausierten beide Quellen."""

    people = [f"Person {n:03d}" for n in range(169)]

    def test_progress_survives_exit_code_1(self):
        self.seed(arxiv="Person 086", openalex="Person 118")
        timed_out = "Person 090"
        arxiv_limited = "Person 009"       # (86 + 92) % 169
        limited = "Person 016"             # (118 + 67) % 169

        code, arxiv_calls, openalex_calls = self.run_tracker(
            arxiv_fetch=lambda n: RuntimeError("Read timed out") if n == timed_out
            else RateLimitError("HTTP 429") if n == arxiv_limited
            else [_publication(n)] if n == "Person 100" else [],
            openalex_fetch=lambda n: RateLimitError("HTTP 429", RETRY_AFTER) if n == limited
            else [_publication(n, "openalex")] if n == "Person 120" else [])

        self.assertEqual(code, 1)
        self.assertEqual(arxiv_calls.index(arxiv_limited), 92)
        self.assertEqual(openalex_calls.index(limited), 67)
        state = self.state()
        self.assertEqual(state.scan_cursors, {"arxiv": arxiv_limited, "openalex": limited})
        self.assertEqual(state.retry, {"arxiv": [timed_out]})
        self.assertEqual(state.paused_until, {
            "arxiv": "2026-12-23T02:53:23Z", "openalex": "2026-12-23T15:51:00Z"})
        self.assertEqual(state.pending, [])
        self.assertEqual(len(state.reports), 1)
        for text in ("Person 100", "Person 120", "2026-12-23 15:51 UTC", "fehlgeschlagen"):
            self.assertIn(text, state.reports[0].body)
            self.assertIn(text, (self.tmp / "LATEST.md").read_text(encoding="utf-8"))

    def test_rate_limit_alone_is_not_an_error(self):
        code, _, _ = self.run_tracker(
            openalex_fetch=lambda n: RateLimitError("HTTP 429", RETRY_AFTER))
        self.assertEqual(code, 0)


class ResumeTests(Harness):
    def test_limited_person_is_first_in_next_run(self):
        self.run_tracker(arxiv_fetch=lambda n: RateLimitError("429", 60) if n == "Cleo C" else [])
        self.now += dt.timedelta(seconds=61)
        _, calls, _ = self.run_tracker()
        self.assertEqual(calls, ["Cleo C", "Dan D", "Eve E", "Ada A", "Bob B"])
        self.assertEqual(self.state().scan_cursors, {})

    def test_failed_person_gets_exactly_one_early_retry(self):
        def broken(name):
            return RuntimeError("kaputt") if name == "Bob B" else []
        self.assertEqual(self.run_tracker(arxiv_fetch=broken)[0], 1)
        _, calls, _ = self.run_tracker(arxiv_fetch=broken)
        self.assertEqual(calls, ["Bob B", "Ada A", "Cleo C", "Dan D", "Eve E"])
        self.assertEqual(self.state().retry, {})
        _, calls, _ = self.run_tracker()
        self.assertEqual(calls, self.people)

    def test_rate_limit_during_retry_keeps_retry_and_cursor(self):
        state = State(self.state_path, scan_cursors={"arxiv": "Dan D"})
        state.retry = {"arxiv": ["Bob B"]}
        state.save()
        _, calls, _ = self.run_tracker(arxiv_fetch=lambda n: RateLimitError("429", 60))
        self.assertEqual(calls, ["Bob B"])
        self.assertEqual(self.state().retry, {"arxiv": ["Bob B"]})
        self.assertEqual(self.state().scan_cursors, {"arxiv": "Dan D"})

    def test_permanent_403_does_not_block_the_list(self):
        reached = set()
        for _ in range(4):
            _, calls, _ = self.run_tracker(
                arxiv_fetch=lambda n: SourcePausedError("403") if n == "Bob B" else [])
            reached.update(calls)
            self.now += dt.timedelta(hours=1)
        self.assertEqual(reached, set(self.people))

    def test_outage_stops_source_but_not_the_other(self):
        code, arxiv_calls, openalex_calls = self.run_tracker(
            arxiv_fetch=lambda n: RuntimeError("Timeout"))
        self.assertEqual(code, 1)
        self.assertEqual(len(arxiv_calls), cli.MAX_CONSECUTIVE_ERRORS)
        self.assertEqual(openalex_calls, self.people)
        self.assertEqual(self.state().scan_cursors, {"arxiv": "Dan D"})

    def test_hard_abort_keeps_findings_and_reports_them_next_run(self):
        def abort(name):
            return KeyboardInterrupt() if name == "Cleo C" else [_publication(name)]
        with self.assertRaises(KeyboardInterrupt):
            self.run_tracker(arxiv_fetch=abort)
        state = self.state()
        self.assertEqual([p.person for p in state.pending], ["Ada A", "Bob B"])
        self.assertEqual(state.scan_cursors, {"arxiv": "Cleo C"})
        self.assertEqual(state.reports, [])

        # Dieselben Arbeiten gelten schon als gesehen und werden trotzdem gemeldet.
        self.run_tracker(arxiv_fetch=lambda n: [_publication(n)] if n < "C" else [])
        body = self.state().reports[0].body
        self.assertEqual(body.count("- **"), 2)

    def test_only_and_dry_run_leave_progress_alone(self):
        self.seed(arxiv="Dan D", openalex="Eve E")
        before = self.state_path.read_text(encoding="utf-8")
        self.run_tracker("--dry-run", arxiv_fetch=lambda n: [_publication(n)])
        self.assertEqual(self.state_path.read_text(encoding="utf-8"), before)
        _, calls, _ = self.run_tracker("--only", "Bob B")
        self.assertEqual(calls, ["Bob B"])
        self.assertEqual(self.state().scan_cursors, {"arxiv": "Dan D", "openalex": "Eve E"})


class PauseTests(Harness):
    def pause_openalex(self, seconds=RETRY_AFTER):
        self.run_tracker(openalex_fetch=lambda n: RateLimitError("429", seconds))

    def test_only_the_limited_source_waits(self):
        self.pause_openalex()
        self.now = dt.datetime(2026, 12, 23, 15, 50, 59, tzinfo=UTC)
        code, arxiv_calls, openalex_calls = self.run_tracker()
        self.assertEqual((code, arxiv_calls, openalex_calls), (0, self.people, []))
        self.now += dt.timedelta(seconds=1)
        _, _, openalex_calls = self.run_tracker()
        self.assertEqual(openalex_calls, self.people)
        self.assertEqual(self.state().paused_until, {})

    def test_ignore_pause(self):
        self.pause_openalex()
        self.assertEqual(self.run_tracker("--ignore-pause")[2], self.people)

    def test_source_defaults_without_retry_after(self):
        self.run_tracker(arxiv_fetch=lambda n: RateLimitError("429"),
                         openalex_fetch=lambda n: SourcePausedError("403"))
        self.assertEqual(self.state().paused_until, {
            "arxiv": "2026-12-23T02:53:23Z", "openalex": "2026-12-23T03:23:23Z"})

    def test_absurd_wait_is_capped(self):
        self.pause_openalex(1e12)
        self.assertEqual(self.state().paused_until["openalex"], "2026-12-30T02:23:23Z")


class HttpPauseTests(Harness):
    @staticmethod
    def response(status, **headers):
        response = requests.Response()
        response.status_code = status
        response.url = "https://api.openalex.org/works?filter=x&mailto=me%40example.org"
        response.headers.update({k.replace("_", "-"): v for k, v in headers.items()})
        return response

    def test_long_wait_is_passed_on_for_429_and_503(self):
        for status in (429, 503):
            http._session.get = mock.Mock(return_value=self.response(status, Retry_After="48457"))
            with self.assertRaises(RateLimitError) as caught:
                http.get("https://example.org")
            self.assertEqual(caught.exception.retry_after, 48457)
            self.assertNotIn("example.org", str(caught.exception).split("mailto")[1])
        http.time.sleep.assert_not_called()

    def test_wait_survives_exhausted_retries(self):
        http._session.get = mock.Mock(return_value=self.response(429, Retry_After="60"))
        with self.assertRaises(RateLimitError) as caught:
            http.get("https://example.org", retries=2)
        self.assertEqual(caught.exception.retry_after, 60)
        self.assertEqual(http.time.sleep.call_count, 2)

    def test_connection_errors_do_not_leak_contact_address(self):
        http._session.get = mock.Mock(
            side_effect=requests.ConnectionError("url: /works?mailto=me%40example.org&x=1"))
        with self.assertRaises(http.HttpError) as caught:
            http.get("https://example.org", retries=0)
        self.assertNotIn("me%40", str(caught.exception))

    def test_openalex_key_is_sent_as_header_only(self):
        ok = self.response(200)
        ok._content = b'{"results": []}'
        http._session.get = mock.Mock(return_value=ok)
        with mock.patch.dict(os.environ, {"OPENALEX_API_KEY": "geheim"}), \
                mock.patch.object(openalex, "_throttle"):
            openalex.fetch(cli.Researcher("Ada A"), dt.date.today())
        kwargs = http._session.get.call_args.kwargs
        self.assertEqual(kwargs["headers"], {"Authorization": "Bearer geheim"})
        self.assertNotIn("geheim", str(kwargs["params"]))


class StateFileTests(Harness):
    def test_version_2_is_migrated(self):
        self.state_path.write_text(json.dumps({
            "version": 2, "entries": {"Ada A|arxiv:1": "2026-12-01"},
            "scan_cursors": {"arxiv": "Dan D"}}), encoding="utf-8")
        _, calls, _ = self.run_tracker()
        self.assertEqual(calls[0], "Dan D")
        data = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(data["version"], 3)
        self.assertIn("Ada A|arxiv:1", data["entries"])

    def test_failed_write_keeps_previous_file(self):
        self.seed(arxiv="Dan D")
        state = self.state()
        state.scan_cursors["arxiv"] = "Eve E"
        with mock.patch("tracker.state.os.replace", side_effect=OSError), \
                self.assertRaises(OSError):
            state.save()
        self.assertEqual(self.state().scan_cursors, {"arxiv": "Dan D"})


if __name__ == "__main__":
    unittest.main()
