import datetime as dt
import unittest
from dataclasses import replace

from tracker.config import Researcher
from tracker.model import Publication
from tracker.report import RunStats, render_latest, render_report


RUN_DATE = dt.date(2026, 12, 3)
STATS = RunStats(
    provider="serpapi", window="letzte 24 Stunden",
    planned_authors=2, completed_authors=2, planned_queries=4, open_queries=0,
    failed_queries=0, page_limited=0, api_calls=4, request_budget=10,
)


class ReportTests(unittest.TestCase):
    def test_confirmed_works_show_coauthors_and_three_distinct_dates(self):
        alice = Researcher("Alice Example", categories=("computer-vision",))
        bob = Researcher("Bob Example")
        paper = Publication(
            source="example.org", pid="doi:10.1000/test", title="Shared paper",
            url="https://example.org/shared", doi="10.1000/test",
            published=dt.date(2026, 11, 12), google_date="vor 9 Stunden",
            discovered_at="2026-12-03T08:18:00Z",
            matched_authors=[bob.name, alice.name],
        )
        other = replace(paper, url="https://example.org/other", doi="10.1000/other",
                        pid="doi:10.1000/other", published=None, google_date=None,
                        matched_authors=[alice.name])
        title, body = render_report([(alice, [paper, other]), (bob, [])], RUN_DATE, STATS, [])

        self.assertIn("Neu gefundene Veröffentlichungen (2)", title)
        self.assertIn("### Alice Example _(computer-vision)_", body)
        self.assertNotIn("### Bob Example", body)
        self.assertIn("Beobachtete Mitautoren **Alice Example, Bob Example**", body)
        self.assertEqual(body.count("[Shared paper](https://example.org/shared)"), 1)
        self.assertIn("[Shared paper](https://example.org/other)", body)
        self.assertIn("example.org · DOI 10.1000/test", body)
        self.assertIn("Publikationsdatum 2026-11-12 · Google-Datumsangabe vor 9 Stunden", body)
        self.assertIn("Entdeckt 2026-12-03T08:18:00Z", body)
        self.assertIn("Publikationsdatum unbekannt · Google-Datumsangabe unbekannt", body)

    def test_partial_run_keeps_failed_limited_and_unresolved_counts_separate(self):
        stats = replace(STATS, provider="searchapi", completed_authors=1, open_queries=2,
                        failed_queries=1, page_limited=1, api_calls=10, budget_limited=True)
        candidate = {"person": "Alice Example", "title": "Blocked paper", "url": "https://example.org/p",
                     "reason": "Autorenliste nicht abrufbar"}
        title, body = render_report([], RUN_DATE, stats, [candidate])
        self.assertIn("(0)", title)
        self.assertIn("SearchApi.io", body)
        self.assertIn("Personen **1 von 2**", body)
        self.assertIn("Offene Abfragen **2 von 4** · davon mit Fehler **1**", body)
        self.assertIn("Erreichte Seitenlimits **1**", body)
        self.assertIn("API-Aufrufe einschließlich Wiederholungen **10 von 10**", body)
        self.assertIn("Request-Budget ist ausgeschöpft", body)
        self.assertNotIn("Alle geplanten Abfragen abgeschlossen", body)
        self.assertIn("Ungeklärte Kandidaten **1**", body)
        self.assertIn("### Ungeklärte Kandidaten", body)
        self.assertIn("[Blocked paper](https://example.org/p) · Alice Example · Autorenliste", body)

    def test_empty_success_has_coverage_note_and_latest_run_timestamp(self):
        title, body = render_report([], RUN_DATE, replace(STATS, empty_queries=4), [])
        self.assertIn("Alle geplanten Abfragen abgeschlossen", body)
        self.assertIn("ohne organische Treffer **4**", body)
        self.assertIn("Offene Abfragen **0 von 4**", body)
        self.assertNotIn("### Ungeklärte Kandidaten", body)
        when = dt.datetime.fromisoformat("2026-12-03T10:23:00+02:00")
        self.assertIn("Letzter Suchlauf am 2026-12-03 08:23 UTC", render_latest(title, body, when))

    def test_interruption_reports_examples_and_full_checkpoint(self):
        examples = ('"Alice" site:arxiv.org · HTTP 429', '"Alice" · offen',
                    '"Bob" · Seitenlimit', '"Bob" site:arxiv.org · offen')
        stats = replace(STATS, completed_authors=0, open_queries=4, interrupted=True,
                        open_examples=examples)
        _, body = render_report([], RUN_DATE, stats, [])
        self.assertIn("vorzeitig unterbrochen", body)
        self.assertIn("data/seen.json", body)
        for example in examples[:3]:
            self.assertIn(example, body)
        self.assertNotIn(examples[3], body)

    def test_candidate_metadata_cannot_change_report_layout_or_link_destination(self):
        candidates = [
            {"title": "[Fake](x)\n@team", "url": "javascript:alert(1)",
             "person": "Alice Example", "reason": "<details>"},
            {"title": "Example two", "url": "https://example.org/a)b",
             "person": "Bob Example", "reason": "Autoren unbekannt"},
        ]
        _, body = render_report([], RUN_DATE, STATS, candidates)
        self.assertNotIn("javascript:", body)
        self.assertNotIn("@team", body)
        self.assertNotIn("<details>", body)
        self.assertNotIn("[Fake](x)", body)
        self.assertIn("[Example two](https://example.org/a%29b)", body)


if __name__ == "__main__":
    unittest.main()
