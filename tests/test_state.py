import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tracker.identity import arxiv_id, canonical_url, identity_keys, normalize_doi
from tracker.model import Publication
from tracker.state import State


BASE = "2612.04113"
TITLE = "Reward Optimization Favors Undetected Violations and Motivated Reasoning"
ARXIV = f"https://arxiv.org/abs/{BASE}"
DOI = "10.1000/example"
JOURNAL = "https://publisher.example/paper/123"
WHEN = "2026-12-03T08:30:00+00:00"


def publication(url=ARXIV, **kwargs):
    return Publication(source="arxiv" if "arxiv.org" in url else "publisher.example",
                       pid="url:" + url, title=kwargs.pop("title", TITLE), url=url, **kwargs)


class IdentityTests(unittest.TestCase):
    def test_arxiv_links_and_ids_have_one_identity(self):
        for value in (ARXIV, f"https://export.arxiv.org/pdf/{BASE}v12.pdf?download=1",
                      f"http://www.arxiv.org/html/{BASE}v2#S1",
                      f"https://doi.org/10.48550/arXiv.{BASE}", f"arXiv:{BASE}v12"):
            with self.subTest(value=value):
                self.assertEqual(arxiv_id(value), BASE)
                if value.startswith("http"):
                    self.assertEqual(canonical_url(value), ARXIV)
        self.assertEqual(arxiv_id("https://arxiv.org/pdf/hep-th/9901001v3.pdf"), "hep-th/9901001")
        self.assertIsNone(arxiv_id("https://mirror.example/abs/" + BASE))
        self.assertIsNone(arxiv_id("https://arxiv.org/search/?query=" + BASE))

    def test_doi_and_canonical_urls(self):
        self.assertEqual(normalize_doi("HTTPS://DX.DOI.ORG/10.1000%2FExample?utm_term=x"), DOI)
        self.assertIn("doi:" + DOI, identity_keys(publication(JOURNAL, doi="DOI:10.1000/Example")))
        self.assertEqual(canonical_url("https://PUBLISHER.example:443/a?utm_source=g&id=1#notes"),
                         "https://publisher.example/a?id=1")
        self.assertNotEqual(canonical_url(JOURNAL + "?id=1"), canonical_url(JOURNAL + "?id=2"))
        self.assertEqual(canonical_url("javascript:void(0)"), "")


class StateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "seen.json"

    def test_legacy_history_is_permanent_and_global(self):
        entries = {"Yoshua Bengio|arxiv:" + BASE + "v1": "2018-01-01",
                   "Yoshua Bengio|openalex:W123": "2018-01-02",
                   "Ada Example|title:a legacy paper": "2018-01-03",
                   "Ada Example|doi:10.1000/Example": "2018-01-04"}
        for version in (1, 2):
            with self.subTest(version=version):
                data = {"version": version, "entries": entries}
                if version == 2:
                    data["scan_cursors"] = {"openalex": "Yoshua Bengio"}
                self.path.write_text(json.dumps(data), encoding="utf-8")
                state = State.load(self.path)
                self.assertTrue(state.is_seen("Another Person", publication()))
                old_work = publication("https://openalex.org/W123", title="Updated title")
                self.assertTrue(state.is_seen("Another Person", old_work))
                state.record(publication(), ["Another Person"])
                state.record(publication(JOURNAL, doi=DOI), ["Another Person"])
                state.record(publication(JOURNAL + "/2", title="A Legacy Paper"), ["Ada Example"])
                self.assertEqual(state.pending_publications(), [])
                state.save()
                reloaded = State.load(self.path)
                self.assertEqual(reloaded.entries, entries)
                self.assertEqual(reloaded.scan_cursors, data.get("scan_cursors", {}))
                self.assertTrue(reloaded.is_seen("Anyone", publication(JOURNAL + "/2")))

    def test_pages_save_progress_candidates_and_pending_report_together(self):
        state = State.load(self.path)
        state.candidates["paper"] = {"status": "blocked"}
        state.queries["one"] = {"q": '"Yoshua Bengio"', "cursor": 2, "status": "open"}
        state.record(publication(discovered_at=WHEN, google_date="9 hours ago"), ["Yoshua Bengio"])
        state.save()
        resumed = State.load(self.path)
        self.assertEqual(resumed.queries, state.queries)
        self.assertEqual(resumed.candidates, state.candidates)
        pending = resumed.pending_publications()
        self.assertEqual(len(pending), 1)
        self.assertIsNone(pending[0].published)
        self.assertEqual((pending[0].discovered_at, pending[0].google_date), (WHEN, "9 hours ago"))
        resumed.acknowledge(pending)
        resumed.save()
        switched_provider = State.load(self.path)
        switched_provider.record(publication(ARXIV.replace("/abs/", "/pdf/") + "v2.pdf",
                                             title="Updated title"), ["Other Author"])
        self.assertEqual(switched_provider.pending_publications(), [])
        switched_provider.save()
        self.assertEqual(json.loads(self.path.read_text())["works"]["arxiv:" + BASE]
                         ["publication"]["matched_authors"], ["Other Author", "Yoshua Bengio"])

    def test_new_records_ignore_title_only_and_merge_on_later_evidence(self):
        state = State.load(self.path)
        state.record(publication(ARXIV + "v3", authors=["First Author"], google_date="yesterday",
                                 discovered_at=WHEN), ["Yoshua Bengio"])
        state.record(publication(JOURNAL, doi=DOI, published=dt.date(2026, 12, 1),
                                 authors=["Second Author"]), ["Ada Example"])
        self.assertEqual(len(state.pending_publications()), 2)
        state.record(publication(JOURNAL + "/abstract", doi=DOI, arxiv_id=BASE), ["Tony Metger"])
        state.save()
        reloaded = State.load(self.path)
        self.assertEqual(len(reloaded.pending_publications()), 1)
        work = reloaded.pending_publications()[0]
        self.assertEqual(work.matched_authors, ["Ada Example", "Tony Metger", "Yoshua Bengio"])
        self.assertEqual(set(work.authors), {"First Author", "Second Author"})
        self.assertEqual((work.arxiv_id, work.doi, work.pid), (BASE, DOI, "arxiv:" + BASE))
        self.assertEqual(work.published, dt.date(2026, 12, 1))
        self.assertEqual((work.discovered_at, work.google_date), (WHEN, "yesterday"))
        self.assertTrue(reloaded.is_seen("Anyone", publication(JOURNAL)))

    def test_late_link_to_reported_work_suppresses_unacknowledged_duplicate(self):
        state = State.load(self.path)
        state.record(publication(), ["Yoshua Bengio"])
        state.acknowledge(state.pending_publications())
        state.record(publication(JOURNAL, doi=DOI), ["Ada Example"])
        state.record(publication(doi=DOI), ["Yoshua Bengio"])
        self.assertEqual(state.pending_publications(), [])

    def test_shared_non_arxiv_url_across_queries(self):
        state = State.load(self.path)
        state.record(publication(JOURNAL + "?utm_source=google"), ["Ada Example"])
        state.record(publication(JOURNAL + "#authors"), ["Tony Metger"])
        work, = state.pending_publications()
        self.assertEqual(work.url, JOURNAL)
        self.assertEqual(work.matched_authors, ["Ada Example", "Tony Metger"])

    def test_failed_replace_leaves_previous_page_and_history_intact(self):
        state = State.load(self.path)
        state.queries["a"] = {"page": 1}
        state.save()
        state.queries["a"]["page"] = 2
        with patch("tracker.state.os.replace", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                state.save()
        self.assertEqual(State.load(self.path).queries["a"]["page"], 1)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])


if __name__ == "__main__":
    unittest.main()
