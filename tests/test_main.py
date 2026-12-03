"""Offline tests from the CLI arguments down to HTTP, files and a second run."""

import datetime as dt
import io
import json
import os
import socket
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import requests

from tracker.__main__ import main
from tracker.state import State


TITLE = "Reward Optimization Favors Undetected Violations and Motivated Reasoning"
ARXIV_ID = "2612.04113"
ABSTRACT = f"https://arxiv.org/abs/{ARXIV_ID}"
DAY_RANGE = ["--start-date", "2026-12-01", "--end-date", "2026-12-03"]
ONE_TEMPLATE = json.dumps(['"{name}"'])
PERSON = ["--only", "Yoshua Bengio"]
CONFIG = """\
researchers:
  - name: Yoshua Bengio
    categories: [foundation-models]
  - Tony Metger
  - name: Fei-Fei Li
    aliases: [Li Fei-Fei]
  - name: Paused Person
    enabled: false
"""
PAPER_HTML = f"""<html><head>
<meta name="citation_title" content="{TITLE}">
<meta name="citation_author" content="Bengio, Yoshua">
<meta name="citation_author" content="Metger, Tony">
<meta name="citation_author" content="Baum, Kevin">
<meta name="citation_date" content="2026/12/02">
<meta name="citation_arxiv_id" content="{ARXIV_ID}">
</head><body></body></html>"""


def organic(link=ABSTRACT, title=TITLE, snippet="Abstract"):
    return {"position": 1, "link": link, "title": title, "snippet": snippet,
            "source": "arXiv", "date": "9 hours ago"}


def page(hits=(), next_start=None):
    data = {"search_metadata": {"status": "Success"}, "organic_results": list(hits)}
    if next_start is not None:
        data["serpapi_pagination"] = {"next": f"https://serpapi.com/search.json?start={next_start}"}
    return data


def response(request, content, status=200):
    result = requests.Response()
    result.request = request
    result.url = request.url
    result.status_code = status
    result.headers["Content-Type"] = "text/html; charset=utf-8" if isinstance(content, str) else "application/json"
    result._content = (content if isinstance(content, str) else json.dumps(content)).encode()
    result._content_consumed = True
    return result


class SearchClock(dt.datetime):
    """Simulate consecutive cron runs without relying on the runner's clock."""

    utc_time = (2026, 12, 3, 5, 30)

    @classmethod
    def now(cls, tz=None):
        value = cls(*cls.utc_time, tzinfo=dt.timezone.utc)
        return value.astimezone(tz) if tz else value.replace(tzinfo=None)


class MainTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name)
        self.config = self.tmp / "researchers.yaml"
        self.config.write_text(CONFIG, encoding="utf-8")
        self.state = self.tmp / "data" / "seen.json"
        self.report = self.tmp / "report.md"
        self.title = self.tmp / "report_title.txt"
        self.latest = self.tmp / "LATEST.md"
        self.args = [
            "--config", str(self.config), "--state", str(self.state),
            "--report", str(self.report), "--title-file", str(self.title),
            "--latest", str(self.latest),
        ]
        self.calls = []
        self.resolve_requests = []
        self.visited = []
        self.html = {ABSTRACT: (200, PAPER_HTML)}
        self.search_reply = lambda host, params: page()
        self.output = io.StringIO()

        # Serving exactly these hosts makes any former source, fallback, PDF
        # download or extra provider visible without relying on DNS or secrets.
        transport = mock.patch("requests.adapters.HTTPAdapter.send", autospec=True, side_effect=self.send)
        transport.start()
        self.addCleanup(transport.stop)
        dns = mock.patch("socket.getaddrinfo", return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
        ])
        dns.start()
        self.addCleanup(dns.stop)

    def send(self, adapter, request, **kwargs):
        url = urlsplit(request.url)
        if url.hostname == "www.searchapi.io" and request.method == "POST":
            body = json.loads(request.body)
            self.assertEqual(body["engine"], "google_resolve")
            self.resolve_requests.append(body["results"])
            return response(request, {"results": [{"link": ABSTRACT}]})
        if url.hostname in ("www.searchapi.io", "serpapi.com"):
            params = {name: values[0] for name, values in parse_qs(url.query).items()}
            self.assertEqual(params["engine"], "google")
            self.calls.append((url.hostname, params))
            reply = self.search_reply(url.hostname, params)
            if isinstance(reply, int):
                result = response(request, {}, reply)
                result.headers["Retry-After"] = "0"
                return result
            return response(request, reply)
        self.visited.append(request.url)
        self.assertIn(request.url, self.html, f"Unexpected publication/source request: {request.url}")
        status, content = self.html[request.url]
        return response(request, content, status)

    def run_cli(self, args=(), *, provider="serpapi", secret=True, **settings):
        env = {"SEARCH_PROVIDER": provider, "SEARCH_RETRIES": "0", **settings}
        key = {"serpapi": "SERPAPI_API_KEY", "searchapi": "SEARCHAPI_API_KEY"}[provider]
        if secret:
            env[key] = "offline-placeholder"
        with mock.patch.dict(os.environ, env, clear=True), redirect_stdout(self.output), redirect_stderr(self.output):
            code = main([*self.args, *args])
        self.assertNotIn("offline-placeholder", self.output.getvalue())
        for path in (self.report, self.title, self.latest, self.state):
            if path.exists():
                self.assertNotIn("offline-placeholder", path.read_text(encoding="utf-8"))
        return code

    def test_daily_queries_use_selected_provider_and_dry_run_writes_nothing(self):
        self.search_reply = lambda host, params: page([organic()])
        self.assertEqual(self.run_cli([*PERSON, "--dry-run"], provider="searchapi"), 0)
        self.assertCountEqual([p["q"] for _, p in self.calls], [
            '"Yoshua Bengio" site:arxiv.org', '"Yoshua Bengio"',
        ])
        for host, params in self.calls:
            self.assertEqual(host, "www.searchapi.io")
            self.assertEqual(params["time_period"], "last_day")
            self.assertNotIn("verbatim", params)
        self.assertIn(TITLE, self.output.getvalue())
        for path in (self.state, self.report, self.title, self.latest):
            self.assertFalse(path.exists(), path.name)

    def test_shared_work_keeps_all_watched_authors_across_providers_and_windows(self):
        self.search_reply = lambda host, params: page([organic(f"https://arxiv.org/pdf/{ARXIV_ID}v1")])
        self.assertEqual(self.run_cli(PERSON), 0)
        self.assertEqual(len(self.calls), 2)
        self.assertTrue(all(host == "serpapi.com" and p["tbs"] == "qdr:d" for host, p in self.calls))
        self.assertEqual(set(self.visited), {ABSTRACT})
        for path in (self.report, self.latest):
            output = path.read_text(encoding="utf-8")
            self.assertEqual(output.count(TITLE), 1)
            self.assertIn("Tony Metger", output)
            self.assertIn("Yoshua Bengio", output)
            self.assertIn("9 hours ago", output)
            self.assertIn("2026-12-02", output)
        self.assertIn("(1)", self.title.read_text())
        self.assertIn("Kevin", self.state.read_text())

        self.calls.clear()
        self.search_reply = lambda host, params: page([organic(f"https://arxiv.org/html/{ARXIV_ID}v2")])
        self.assertEqual(self.run_cli([*DAY_RANGE, *PERSON], provider="searchapi"), 0)
        self.assertEqual(len(self.calls), 2)
        for host, params in self.calls:
            self.assertEqual(host, "www.searchapi.io")
            self.assertEqual(params["time_period_min"], "12/01/2026")
            self.assertEqual(params["time_period_max"], "12/03/2026")
        self.assertFalse(self.report.exists(), "A repeated paper must not trigger an issue")
        self.assertFalse(self.title.exists())
        self.assertNotIn(TITLE, self.latest.read_text())

    def test_empty_organic_results_ignore_news_and_ai_overview(self):
        self.search_reply = lambda host, params: {
            **page(), "news_results": [organic()],
            "ai_overview": {"text_blocks": [{"type": "paragraph", "snippet": TITLE}]},
        }
        code = self.run_cli(PERSON, SEARCH_QUERY_TEMPLATES=ONE_TEMPLATE)
        self.assertEqual(code, 0)
        self.assertEqual(self.visited, [])
        self.assertFalse(self.report.exists())
        self.assertTrue(self.latest.exists())
        latest = self.latest.read_text()
        self.assertNotIn(TITLE, latest)
        self.assertIn("Erfolgreiche Abfragen ohne organische Treffer **1**", latest)
        self.assertIn("Alle geplanten Abfragen abgeschlossen", latest)
        self.assertFalse(State.load(self.state).candidates)

    def test_blocked_verification_keeps_candidate_with_other_work_confirmed(self):
        blocked = "https://arxiv.org/abs/2612.01111"
        wrong = "https://arxiv.org/abs/2612.02222"
        self.html[blocked] = (403, "Restricted")
        self.html[wrong] = (200, """<html><head>
            <meta name="citation_title" content="Wrong Author">
            <meta name="citation_author" content="Li, Fei-yang">
            </head><body>References include Fei-Fei Li</body></html>""")
        self.search_reply = lambda host, params: page([
            organic(wrong, "Wrong Author", "References include Fei-Fei Li"),
            organic(blocked, "Blocked Preprint"), organic(),
        ])
        self.assertEqual(self.run_cli(["--only", "Fei-Fei Li"], SEARCH_QUERY_TEMPLATES=ONE_TEMPLATE), 0)
        self.assertIn("(1)", self.title.read_text())
        self.assertIn(TITLE, self.report.read_text())
        self.assertIn("Blocked Preprint", self.latest.read_text())
        state = State.load(self.state)
        self.assertTrue(any("Blocked Preprint" in str(item) for item in state.candidates.values()))
        confirmed, _, _ = self.report.read_text().partition("### Ungeklärte Kandidaten")
        self.assertNotIn("Wrong Author", confirmed)

    def test_missing_selected_secret_retains_queries_without_http(self):
        code = self.run_cli(PERSON, secret=False, SEARCHAPI_API_KEY="unused-alternative")
        self.assertEqual(code, 1)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.report.exists())
        self.assertTrue(State.load(self.state).queries)
        self.assertIn("SERPAPI_API_KEY", self.output.getvalue() + self.latest.read_text())

    def test_error_on_next_page_preserves_first_page_and_retries_failed_cursor(self):
        def fail_second(host, params):
            if int(params.get("start", "0")) == 0:
                return page([organic()], next_start=7)
            return 429

        args = [*DAY_RANGE, *PERSON]
        self.search_reply = fail_second
        self.assertEqual(self.run_cli(args, SEARCH_QUERY_TEMPLATES=ONE_TEMPLATE), 1)
        self.assertEqual([int(p.get("start", "0")) for _, p in self.calls], [0, 7])
        self.assertIn(TITLE, self.report.read_text())
        self.assertIn("429", self.latest.read_text() + self.output.getvalue())
        self.assertIn("davon mit Fehler **1**", self.latest.read_text())
        self.calls.clear()

        def timeout(host, params):
            raise requests.Timeout("offline timeout")

        self.search_reply = timeout
        self.assertEqual(self.run_cli(args, SEARCH_QUERY_TEMPLATES=ONE_TEMPLATE), 1)
        self.assertEqual([p.get("start") for _, p in self.calls], ["7"])
        self.assertFalse(self.report.exists())
        self.calls.clear()

        self.search_reply = lambda host, params: page()
        self.assertEqual(self.run_cli(args, SEARCH_QUERY_TEMPLATES=ONE_TEMPLATE), 0)
        self.assertEqual([p.get("start") for _, p in self.calls], ["7"])
        self.assertEqual(self.calls[0][1]["tbs"], "cdr:1,cd_min:12/01/2026,cd_max:12/03/2026")
        self.assertFalse(self.report.exists())

    def assert_limit_resumes(self, expected_status, **limit):
        args = [*DAY_RANGE, *PERSON]
        self.search_reply = lambda host, params: page([organic()], next_start=7)
        self.assertEqual(self.run_cli(args, SEARCH_QUERY_TEMPLATES=ONE_TEMPLATE, **limit), 0)
        self.assertEqual(len(self.calls), 1)
        self.assertIn(expected_status, self.latest.read_text())
        self.assertIn("Offene Abfragen **1 von 1**", self.latest.read_text())
        self.assertIn(TITLE, self.report.read_text())
        self.calls.clear()
        self.search_reply = lambda host, params: page()
        self.assertEqual(self.run_cli(args, SEARCH_QUERY_TEMPLATES=ONE_TEMPLATE), 0)
        self.assertEqual([p.get("start") for _, p in self.calls], ["7"])
        self.assertFalse(self.report.exists())

    def test_open_serpapi_cursor_is_not_used_as_searchapi_page(self):
        args = [*DAY_RANGE, *PERSON]
        self.search_reply = lambda host, params: page([organic()], next_start=7)
        self.assertEqual(self.run_cli(args, SEARCH_QUERY_TEMPLATES=ONE_TEMPLATE,
                                      SEARCH_PAGE_BUDGET="1"), 0)
        self.calls.clear()
        self.search_reply = lambda host, params: page([organic()])
        self.assertEqual(self.run_cli(args, provider="searchapi", SEARCH_QUERY_TEMPLATES=ONE_TEMPLATE), 0)
        self.assertEqual([p["page"] for _, p in self.calls], ["1"])
        self.assertFalse(self.report.exists())
        self.assertIn("Alle geplanten Abfragen abgeschlossen", self.latest.read_text())

    def test_custom_template_and_domains_include_configured_aliases(self):
        self.assertEqual(self.run_cli(["--only", "Fei-Fei Li"],
                                      SEARCH_QUERY_TEMPLATES=json.dumps(['site:{domain} "{name}"']),
                                      SEARCH_DOMAINS=json.dumps(["arxiv.org", "aclanthology.org"])), 0)
        queries = [p["q"] for _, p in self.calls]
        self.assertEqual(len(queries), 2)
        for domain in ("arxiv.org", "aclanthology.org"):
            self.assertTrue(any(f"site:{domain}" in query for query in queries))
        self.assertTrue(all('"Fei-Fei Li"' in q and '"Li Fei-Fei"' in q for q in queries))

    def test_same_day_resume_freezes_a_rolling_filter_once_then_uses_its_cursor(self):
        with mock.patch("datetime.datetime", SearchClock):
            self.search_reply = lambda host, params: page([organic()], next_start=7)
            for hour in (5, 6):
                SearchClock.utc_time = (2026, 12, 3, hour, 30)
                self.assertEqual(self.run_cli(PERSON, SEARCH_QUERY_TEMPLATES=ONE_TEMPLATE,
                                              SEARCH_PAGE_BUDGET="1"), 0)
            SearchClock.utc_time = (2026, 12, 3, 7, 30)
            self.search_reply = lambda host, params: page()
            self.assertEqual(self.run_cli(PERSON, SEARCH_QUERY_TEMPLATES=ONE_TEMPLATE), 0)
        fixed = "cdr:1,cd_min:12/02/2026,cd_max:12/03/2026"
        self.assertEqual([(p["tbs"], p.get("start", "0")) for _, p in self.calls], [
            ("qdr:d", "0"), (fixed, "0"), (fixed, "7"),
        ])
        self.assertFalse(self.report.exists())

    def test_tomorrows_run_restarts_yesterdays_open_window_before_todays_search(self):
        with mock.patch("datetime.datetime", SearchClock):
            SearchClock.utc_time = (2026, 12, 2, 5, 30)
            self.search_reply = lambda host, params: page([organic()], next_start=7)
            self.assertEqual(self.run_cli(PERSON, SEARCH_QUERY_TEMPLATES=ONE_TEMPLATE,
                                          SEARCH_PAGE_BUDGET="1"), 0)
            SearchClock.utc_time = (2026, 12, 3, 5, 30)
            self.calls.clear()
            self.search_reply = lambda host, params: page()
            self.assertEqual(self.run_cli(PERSON, SEARCH_QUERY_TEMPLATES=ONE_TEMPLATE), 0)
        self.assertEqual([(p["tbs"], p.get("start", "0")) for _, p in self.calls], [
            ("cdr:1,cd_min:12/01/2026,cd_max:12/02/2026", "0"),
            ("qdr:d", "0"),
        ])
        self.assertIn("Alle geplanten Abfragen abgeschlossen", self.latest.read_text())

    def test_budget_during_link_resolution_preserves_direct_hit_and_retries_page(self):
        args = [*DAY_RANGE, *PERSON]
        wrapper = {**organic("https://www.google.com/goto?opaque=1"), "link_token": "fixture-token"}
        self.search_reply = lambda host, params: page([organic(), wrapper])
        self.assertEqual(self.run_cli(args, provider="searchapi", SEARCH_QUERY_TEMPLATES=ONE_TEMPLATE,
                                      SEARCH_REQUEST_BUDGET="1"), 0)
        self.assertIn("Request-Budget ist ausgeschöpft", self.latest.read_text())
        self.assertIn("Offene Abfragen **1 von 1**", self.latest.read_text())
        self.assertIn(TITLE, self.report.read_text())
        self.assertEqual(self.resolve_requests, [])
        self.calls.clear()
        self.assertEqual(self.run_cli(args, provider="searchapi", SEARCH_QUERY_TEMPLATES=ONE_TEMPLATE,
                                      SEARCH_REQUEST_BUDGET="2"), 0)
        self.assertEqual([p["page"] for _, p in self.calls], ["1"])
        self.assertEqual(len(self.resolve_requests), 1)
        self.assertFalse(self.report.exists())
        self.assertIn("Alle geplanten Abfragen abgeschlossen", self.latest.read_text())
        self.assertFalse(State.load(self.state).candidates)

    def test_verified_foreign_byline_removes_previously_blocked_candidate(self):
        args = [*DAY_RANGE, *PERSON]
        candidate = "https://arxiv.org/abs/2612.03333"
        self.html[candidate] = (403, "Restricted")
        self.search_reply = lambda host, params: page([organic(candidate, "Unrelated Study")])
        self.assertEqual(self.run_cli(args, SEARCH_QUERY_TEMPLATES=ONE_TEMPLATE), 0)
        self.assertTrue(State.load(self.state).candidates)
        self.html[candidate] = (200, """<html><head>
            <meta name="citation_title" content="Unrelated Study">
            <meta name="citation_author" content="Unrelated Author"></head></html>""")
        self.assertEqual(self.run_cli(PERSON, SEARCH_QUERY_TEMPLATES=ONE_TEMPLATE), 0)
        self.assertFalse(State.load(self.state).candidates)
        self.assertFalse(self.report.exists())

    def test_saved_page_survives_termination_before_report_is_written(self):
        def stop_after_checkpoint(host, params):
            if params.get("start", "0") == "0":
                return page([organic()], next_start=7)
            raise SystemExit("simulated worker shutdown")

        args = [*DAY_RANGE, *PERSON]
        self.search_reply = stop_after_checkpoint
        with self.assertRaisesRegex(SystemExit, "simulated worker shutdown"):
            self.run_cli(args, SEARCH_QUERY_TEMPLATES=ONE_TEMPLATE)
        self.assertFalse(self.latest.exists())
        self.assertTrue(State.load(self.state).pending_publications())
        self.calls.clear()
        self.search_reply = lambda host, params: page()
        self.assertEqual(self.run_cli(args, SEARCH_QUERY_TEMPLATES=ONE_TEMPLATE), 0)
        self.assertEqual([p["start"] for _, p in self.calls], ["7"])
        self.assertEqual(self.report.read_text().count(TITLE), 1)
        self.assertFalse(State.load(self.state).pending_publications())

    def test_request_budget_keeps_next_page(self):
        self.assert_limit_resumes("Request-Budget ist ausgeschöpft", SEARCH_REQUEST_BUDGET="1")

    def test_page_limit_keeps_next_page(self):
        self.assert_limit_resumes("Erreichte Seitenlimits **1**", SEARCH_PAGE_BUDGET="1")


if __name__ == "__main__":
    unittest.main()
