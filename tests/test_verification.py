import datetime as dt
import json
import unittest
from unittest.mock import MagicMock, patch

from tracker.config import Researcher
from tracker.verification import PageUnavailable, fetch_html, verify


FOUND = dt.datetime(2026, 12, 3, 10, tzinfo=dt.timezone.utc)
TITLE = "Reward Optimization Favors Undetected Violations and Motivated Reasoning"
BENGIO = Researcher("Yoshua Bengio")
FEI = Researcher("Fei-Fei Li", aliases=("Li Fei-Fei",), affiliations=("Stanford",), coauthors=("Jia Deng",))
BENGIO_URL = "https://arxiv.org/abs/2612.04113"
URL = "https://publisher.example/articles/machines"


def meta(key, value):
    return f'<meta name="{key}" content="{value}">'


def ld(value):
    return '<script type="application/ld+json">' + json.dumps(value) + '</script>'


def article(*authors):
    return meta("citation_title", TITLE) + "".join(meta("citation_author", a) for a in authors)


class VerificationTests(unittest.TestCase):
    def check(self, html, people=(BENGIO,), url=URL, **hit):
        organic = {"link": url, "date": "9 hours ago", "title": "Google title", **hit}
        with patch("tracker.verification.fetch_html", return_value=(url, html)):
            return verify(organic, people, FOUND)

    def test_real_bengio_abstract_head(self):
        # Highwire metadata transcribed from https://arxiv.org/abs/2612.04113.
        html = (article("Bengio, Yoshua", "Metger, Tony", "Baum, Kevin")
                + meta("citation_date", "2026/12/02") + meta("citation_arxiv_id", "2612.04113")
                + '<body><td class="tablecell subjects"><span class="primary-subject">'
                  'Artificial Intelligence (cs.AI)</span>; Machine Learning (cs.LG)</td>')
        hit = {"link": "https://arxiv.org/pdf/2612.04113v1.pdf", "date": "9 hours ago"}
        with patch("tracker.verification.fetch_html", return_value=(BENGIO_URL, html)) as fetch:
            result = verify(hit, [BENGIO, Researcher("Tony Metger")], FOUND)
        fetch.assert_called_once_with(BENGIO_URL)
        self.assertEqual(result.status, "confirmed")
        self.assertEqual(result.matched_names, ("Yoshua Bengio", "Tony Metger"))
        paper = result.publication
        self.assertEqual((paper.title, paper.url, paper.arxiv_id), (TITLE, BENGIO_URL, "2612.04113"))
        self.assertEqual(paper.authors, ["Bengio, Yoshua", "Metger, Tony", "Baum, Kevin"])
        self.assertEqual(paper.published, dt.date(2026, 12, 2))
        self.assertEqual(paper.google_date, "9 hours ago")
        self.assertEqual(paper.discovered_at, FOUND.isoformat())
        self.assertEqual(paper.categories, ["cs.AI", "cs.LG"])

    def test_canonical_journal_url_survives_arxiv_and_doi_metadata(self):
        html = (article("Yoshua Bengio") + meta("citation_arxiv_id", "2612.04113")
                + meta("citation_doi", "10.1234/Journal") + f'<link rel="canonical" href="{URL}">')
        paper = self.check(html).publication
        self.assertEqual((paper.pid, paper.doi, paper.url), ("arxiv:2612.04113", "10.1234/journal", URL))
        via_arxiv_doi = self.check(html, url="https://doi.org/10.48550/arXiv.2612.04113").publication
        self.assertEqual(via_arxiv_doi.doi, "10.1234/journal")

    def test_similar_names_never_confirmed_even_with_matching_affiliation_and_coauthor(self):
        for other in ("Fei Li", "Fei-yang Li", "F. Li"):
            with self.subTest(other=other):
                html = (article(other) + meta("citation_author_institution", "Stanford University")
                        + meta("citation_author", "Jia Deng"))
                self.assertEqual(self.check(html, (FEI,)).status, "unresolved")
        for spelling in ("Li, Fei-Fei", "Li Fei-Fei", "Fei Fei Li"):
            with self.subTest(spelling=spelling):
                self.assertEqual(self.check(article(spelling), (FEI,)).matched_names, ("Fei-Fei Li",))

    def test_author_specific_evidence(self):
        html = article("Fei-Fei Li") + meta("citation_author_institution", "Other Institute")
        html += meta("citation_author", "Other Person") + meta("citation_author_institution", "Stanford")
        self.assertEqual(self.check(html, (FEI,)).status, "unresolved")
        self.assertEqual(self.check(html + meta("citation_author", "Jia Deng"), (FEI,)).status, "confirmed")
        html = article("Fei-Fei Li") + meta("citation_author_institution", "Stanford University")
        self.assertEqual(self.check(html, (FEI,)).status, "confirmed")

    def test_configured_coauthor_without_affiliation(self):
        person = Researcher("Sample Person", coauthors=("Jane Doe",))
        self.assertEqual(self.check(article("Sample Person"), (person,)).status, "unresolved")
        self.assertEqual(self.check(article("Sample Person", "Jane Doe"), (person,)).status, "confirmed")

    def test_category_filters_retained_for_common_names(self):
        person = Researcher("David Silver", sources=("arxiv",), arxiv_categories=("cs.",))
        html = article("David Silver")
        self.assertEqual(self.check(html, (person,)).status, "ignored")
        self.assertEqual(self.check(html, (person,), BENGIO_URL).status, "unresolved")
        subjects = '<td class="subjects">(math.PR)</td>'
        self.assertEqual(self.check(html + subjects, (person,), BENGIO_URL).status, "ignored")
        subjects = '<td class="subjects">(cs.LG)</td>'
        self.assertEqual(self.check(html + subjects, (person,), BENGIO_URL).status, "confirmed")

    def test_organic_author_fields_survive_missing_page_byline_without_confirming(self):
        names = [{"name": "Yoshua Bengio"}, {"givenName": "Tony", "familyName": "Metger"},
                 "Kevin Baum", {"url": "https://author.example/profile"}, " "]
        result = self.check(meta("citation_title", TITLE), authors=names)
        self.assertEqual(result.status, "unresolved")
        self.assertEqual(result.publication.authors, ["Yoshua Bengio", "Tony Metger", "Kevin Baum"])
        self.assertFalse(result.matched_names)
        self.assertFalse(result.publication.matched_authors)

    def test_scholarly_jsonld_without_google_date_or_publication_date(self):
        schema = {"@type": "ScholarlyArticle", "headline": TITLE,
                  "author": [{"@type": "Person", "givenName": "Yoshua", "familyName": "Bengio"}],
                  "identifier": {"@type": "PropertyValue", "propertyID": "doi", "value": "10.1234/Example"},
                  "dateModified": "2026-12-03"}
        result = self.check(ld(schema), date=None)
        self.assertEqual(result.status, "confirmed")
        self.assertEqual(result.publication.pid, "doi:10.1234/example")
        self.assertEqual(result.publication.doi, "10.1234/example")
        self.assertIsNone(result.publication.google_date)
        self.assertIsNone(result.publication.published)

    def test_references_and_snippets_are_never_authorship(self):
        citation = {"@type": "ScholarlyArticle", "headline": "Cited work", "author": "Yoshua Bengio"}
        html = (article("Another Person") + meta("citation_reference", "Bengio, Yoshua")
                + ld({"@type": "WebPage", "citation": citation}) + "<body>Yoshua Bengio")
        result = self.check(html, authors=["Yoshua Bengio"], snippet="Yoshua Bengio")
        self.assertEqual(result.status, "ignored")
        result = self.check(ld({"@graph": [dict(citation, url="https://elsewhere.example/work")]}))
        self.assertEqual(result.status, "unresolved")

    def test_social_news_and_multiple_titles(self):
        for url in ("https://news.example/news/update", "https://www.linkedin.com/posts/paper"):
            with patch("tracker.verification.fetch_html") as fetch:
                self.assertEqual(verify({"link": url}, [BENGIO], FOUND).status, "ignored")
                fetch.assert_not_called()
        for kind in ("NewsArticle", "BlogPosting"):
            self.assertEqual(self.check(ld({"@type": kind}) + article("Yoshua Bengio")).status, "ignored")
        self.assertEqual(self.check(article("Yoshua Bengio") + meta("citation_title", "Other")).status,
                         "unresolved")

    def test_invalid_metadata_links_and_partial_date(self):
        html = (article("Yoshua Bengio") + '<link rel="canonical" href="https://[bad-url">'
                + ld({"@type": "ScholarlyArticle", "url": "https://[invalid", "author": "Other Person"})
                + meta("citation_publication_date", "2026") + meta("citation_online_date", "2026-11-30"))
        result = self.check(html)
        self.assertEqual(result.status, "confirmed")
        self.assertEqual(result.publication.url, URL)
        self.assertEqual(result.publication.published, dt.date(2026, 11, 30))

    def test_news_and_social_after_redirect(self):
        for target in ("https://www.linkedin.com/posts/paper", "https://press.example/news/research"):
            with self.subTest(target=target), patch("tracker.verification.fetch_html",
                                                   return_value=(target, article("Yoshua Bengio"))):
                self.assertEqual(verify({"link": URL}, [BENGIO], FOUND).status, "ignored")

    def test_known_repository_article_routes_remain_pending_on_failures(self):
        urls = [
            "https://openreview.net/forum?id=example", "https://pubmed.ncbi.nlm.nih.gov/12345678/",
            "https://www.biorxiv.org/content/10.1101/2026.01.01.123456v2",
            "https://aclanthology.org/2025.acl-long.23/",
        ]
        for url in urls:
            with self.subTest(url=url), patch("tracker.verification.fetch_html", side_effect=PageUnavailable()):
                self.assertEqual(verify({"link": url}, [BENGIO], FOUND).status, "unresolved")

    def test_blocked_pages_retain_google_fields_and_pending_status(self):
        with patch("tracker.verification.fetch_html", side_effect=PageUnavailable("HTTP 403")):
            result = verify({"link": URL, "title": TITLE, "date": "9 hours ago", "authors": ["Y. Bengio"]},
                            [BENGIO], FOUND)
        self.assertEqual(result.status, "unresolved")
        self.assertEqual(result.reason, "HTTP 403")
        self.assertEqual(result.publication.authors, ["Y. Bengio"])
        self.assertEqual(result.publication.google_date, "9 hours ago")
        self.assertIsNone(result.publication.published)
        with patch("tracker.verification.fetch_html") as fetch:
            result = verify({"link": "https://www.google.com/url?id=paper", "resolution_error": True},
                            [BENGIO], FOUND)
            self.assertEqual(result.status, "unresolved")
            fetch.assert_not_called()


class FetchTests(unittest.TestCase):
    @patch("tracker.verification.requests.get")
    @patch("tracker.verification.socket.getaddrinfo")
    def test_pdf_and_private_redirect(self, lookup, get):
        public = [(2, 1, 6, "", ("8.8.8.8", 443))]
        lookup.return_value = public
        with self.assertRaisesRegex(PageUnavailable, "PDF"):
            fetch_html("https://publisher.example/archive/published.pdf")
        get.assert_not_called()

        lookup.side_effect = [public, [(2, 1, 6, "", ("127.0.0.1", 443))]]
        response = get.return_value.__enter__.return_value
        response.is_redirect = True
        response.headers = {"Location": "http://localhost/private"}
        with self.assertRaisesRegex(PageUnavailable, "öffentliche"):
            fetch_html(URL)
        self.assertEqual(get.call_count, 1)

    @patch("tracker.verification._public_destination")
    @patch("tracker.verification.requests.get")
    def test_content_type_checked_before_reading_body(self, get, check):
        response = MagicMock(is_redirect=False, status_code=200, headers={"Content-Type": "application/pdf"})
        get.return_value.__enter__.return_value = response
        with self.assertRaisesRegex(PageUnavailable, "HTML"):
            fetch_html(URL)
        response.iter_content.assert_not_called()


if __name__ == "__main__":
    unittest.main()
