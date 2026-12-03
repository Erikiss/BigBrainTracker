"""Verify organic web results against the linked publication's own byline."""

from __future__ import annotations

import datetime as dt
import ipaddress
import json
import re
import socket
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import requests

from .config import Researcher
from .http import USER_AGENT
from .identity import arxiv_id, canonical_url, normalize_doi
from .model import Publication
from .names import matches, name_tokens, title_key


@dataclass
class Verification:
    status: str
    publication: Publication | None = None
    matched_names: tuple[str, ...] = ()
    reason: str = ""


class PageUnavailable(Exception):
    """The landing page could not be verified; safe to display in the report."""


_MAX_HTML_BYTES = 2 * 1024 * 1024
_SOCIAL = {"x.com", "twitter.com", "facebook.com", "instagram.com", "linkedin.com",
           "youtube.com", "youtu.be", "reddit.com", "bsky.app", "threads.net", "tiktok.com"}
_NON_PAPER_PATH = re.compile(r"/(?:news|press-releases?|blog|social|search|list|authors?|profile)(?:/|$)", re.I)
_PAPER_PATH = re.compile(r"/(?:papers?|preprints?|works?|abstracts?|articles?|doi|abs|pdf|proceedings)(?:/|$)", re.I)


def _non_paper_url(url: str) -> bool:
    parts = urlsplit(url)
    host = parts.hostname or ""
    return (any(host == d or host.endswith("." + d) for d in _SOCIAL)
            or bool(_NON_PAPER_PATH.search(parts.path)))


def _article_location(host: str, path: str) -> bool:
    if _PAPER_PATH.search(path) or path.lower().endswith(".pdf"):
        return True
    if host in {"openreview.net", "www.openreview.net"}:
        return path.rstrip("/") == "/forum"
    if host == "pubmed.ncbi.nlm.nih.gov":
        return path.strip("/").isdigit()
    if host in {"biorxiv.org", "www.biorxiv.org", "medrxiv.org", "www.medrxiv.org"}:
        return path.startswith("/content/10.")
    return host == "aclanthology.org" and bool(re.match(r"^/(?:\d{4}\.|[A-Z]\d{2}-)", path))


def _canonical_link(base: str, link: str) -> str:
    try:
        return canonical_url(urljoin(base, link))
    except ValueError:
        return ""


def _public_destination(url: str) -> None:
    parts = urlsplit(url)
    if (parts.scheme not in {"https", "http"} or not parts.hostname or parts.username is not None
            or parts.port not in {None, 80, 443}):
        raise PageUnavailable("Unzulässige Zieladresse")
    try:
        addresses = socket.getaddrinfo(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM)
    except OSError:
        raise PageUnavailable("Zielhost nicht erreichbar") from None
    if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
        raise PageUnavailable("Keine öffentliche Zieladresse")


def fetch_html(url: str) -> tuple[str, str]:
    """Fetch bounded HTML, checking every redirect before opening its target."""
    for _ in range(6):
        try:
            _public_destination(url)
            if urlsplit(url).path.lower().endswith(".pdf"):
                raise PageUnavailable("Nur PDF-Link vorhanden")
            with requests.get(url, headers={"Accept": "text/html, application/xhtml+xml",
                                            "User-Agent": USER_AGENT},
                              allow_redirects=False, stream=True, timeout=(5, 10)) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers["Location"])
                    continue
                if response.status_code != 200:
                    raise PageUnavailable(f"Publikationsseite: HTTP {response.status_code}")
                media_type = response.headers.get("Content-Type", "").partition(";")[0].strip().lower()
                if media_type not in {"text/html", "application/xhtml+xml"}:
                    raise PageUnavailable("Keine HTML-Publikationsseite verfügbar")
                data = bytearray()
                for chunk in response.iter_content(chunk_size=16384):
                    data.extend(chunk)
                    if len(data) > _MAX_HTML_BYTES:
                        raise PageUnavailable("HTML-Größenlimit erreicht")
                encoding = requests.utils.get_encoding_from_headers(response.headers) or "utf-8"
                if encoding.lower() == "iso-8859-1" and "charset" not in response.headers["Content-Type"].lower():
                    encoding = "utf-8"
                return url, data.decode(encoding, errors="replace")
        except (requests.RequestException, OSError, ValueError, LookupError):
            raise PageUnavailable("Publikationsseite nicht erreichbar") from None
    raise PageUnavailable("Weiterleitungslimit erreicht")


def _text(value: object) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _list(value: object) -> list:
    return value if isinstance(value, list) else [value] if value else []


@dataclass
class Author:
    name: str
    affiliations: list[str] = field(default_factory=list)


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.meta: dict[str, list[str]] = defaultdict(list)
        self.authors: list[Author] = []
        self.canonical = ""
        self.jsonld: list[dict] = []
        self.script: list[str] | None = None
        self.in_body = False
        self.subjects = False
        self.categories: list[str] = []

    def handle_starttag(self, tag, attrs):
        values = {k: v or "" for k, v in attrs}
        if tag == "body":
            self.in_body = True
        if tag == "meta" and not self.in_body:
            key = (values.get("name") or values.get("property", "")).lower()
            content = _text(values.get("content"))
            if content:
                self.meta[key].append(content)
                if key == "citation_author":
                    self.authors.append(Author(content))
                if key == "citation_author_institution" and self.authors:
                    self.authors[-1].affiliations.append(content)
        if tag == "link" and not self.in_body and "canonical" in values.get("rel", "").lower().split():
            self.canonical = values.get("href", "")
        if tag == "script" and values.get("type", "").lower() == "application/ld+json":
            self.script = []
        if tag == "td":
            self.subjects = "subjects" in values.get("class", "").split()

    def handle_data(self, data):
        if self.script is not None:
            self.script.append(data)
        if self.subjects:
            self.categories.extend(re.findall(r"\(([\w.-]+)\)", data))

    def handle_endtag(self, tag):
        if tag == "td":
            self.subjects = False
        if tag == "script" and self.script is not None:
            try:
                items = _list(json.loads("".join(self.script)))
                self.jsonld.extend(item for item in items if isinstance(item, dict))
            except (ValueError, RecursionError):
                pass
            self.script = None

    def first(self, *keys: str) -> str:
        return next((self.meta[k][0] for k in keys if self.meta[k]), "")


def _kind(node: dict) -> set[str]:
    return {_text(t).rstrip("/").rsplit("/", 1)[-1] for t in _list(node.get("@type"))}


def _primary_article(page: _Page, url: str) -> dict:
    """Only take a top-level scholarly article or the linked page's main entity.

    In particular, do not traverse citation, mentions, itemListElement or
    arbitrary nested objects which might describe a referenced work.
    """
    base = canonical_url(url)
    scholarly = {"ScholarlyArticle", "MedicalScholarlyArticle"}
    candidates = []
    for block in page.jsonld:
        for node in [block, *_list(block.get("@graph"))]:
            if not isinstance(node, dict):
                continue
            if _kind(node) & {"WebPage", "ItemPage"}:
                entity = node.get("mainEntity")
                if isinstance(entity, dict) and _kind(entity) & scholarly:
                    candidates.append(entity)
            if _kind(node) & scholarly:
                location = node.get("url") or node.get("mainEntityOfPage") or node.get("@id")
                if isinstance(location, dict):
                    location = location.get("@id") or location.get("url")
                if isinstance(location, str) and _canonical_link(url, location) == base:
                    candidates.append(node)
                elif node is block and not location:
                    candidates.append(node)
    return candidates[0] if len(candidates) == 1 else {}


def _schema_authors(article: dict) -> list[Author]:
    byline = []
    for item in _list(article.get("author")):
        if isinstance(item, str) and _text(item):
            byline.append(Author(_text(item)))
        elif isinstance(item, dict):
            name = _text(item.get("name")) or _text(" ".join(
                _text(item.get(key)) for key in ("givenName", "familyName")))
            affiliations = [_text(a.get("name") if isinstance(a, dict) else a)
                            for a in _list(item.get("affiliation"))]
            if name:
                byline.append(Author(name, [a for a in affiliations if a]))
    return byline


def _date(value: str) -> dt.date | None:
    match = re.fullmatch(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:T.*)?", value)
    if match:
        try:
            return dt.date(*map(int, match.groups()))
        except ValueError:
            pass
    return None


def _name_status(author: str, targets: tuple[str, ...]) -> str:
    tokens = name_tokens(author)
    if len(tokens) < 2:
        return "absent"
    uncertain = False
    for target in targets:
        t = name_tokens(target)
        if tokens == t:
            return "confirmed"
        if len(t) < 2 or tokens[-1] != t[-1]:
            continue
        if matches(author, [target]) and len(t) == 2 and all(len(x) == 1 for x in tokens[1:-1]):
            return "confirmed"
        if tokens[0] == t[0] or len(tokens[0]) == 1 and t[0].startswith(tokens[0]):
            uncertain = True
    return "uncertain" if uncertain else "absent"


def _author_status(person: Researcher, byline: list[Author], publication: Publication) -> str:
    if person.sources == ("arxiv",) and not publication.arxiv_id:
        return "absent"
    uncertain = False
    targets = person.search_names()
    for author in byline:
        status = _name_status(author.name, targets)
        if status != "confirmed":
            uncertain |= status == "uncertain"
            continue
        if publication.arxiv_id and person.arxiv_categories:
            if not publication.categories:
                uncertain = True
                continue
            if not any(c.startswith(person.arxiv_categories) for c in publication.categories):
                continue
        # A supplied author affiliation can corroborate an otherwise common
        # name. A known collaborator also corroborates a move to a new lab.
        if (person.affiliations and author.affiliations) or (person.coauthors and not person.affiliations):
            affiliation_ok = any(
                f" {title_key(hint)} " in f" {title_key(institution)} "
                for hint in person.affiliations for institution in author.affiliations
            )
            coauthor_ok = any(other is not author and matches(other.name, person.coauthors) for other in byline)
            if not (affiliation_ok or coauthor_ok):
                uncertain = True
                continue
        return "confirmed"
    return "uncertain" if uncertain else "absent"


def verify(hit: dict, researchers: Iterable[Researcher], discovered_at: dt.datetime) -> Verification:
    raw_url = _text(hit.get("link"))
    url = canonical_url(raw_url)
    if not url:
        return Verification("ignored")
    parts = urlsplit(url)
    host = parts.hostname or ""
    if _non_paper_url(url):
        return Verification("ignored")
    aid, doi = arxiv_id(raw_url), normalize_doi(raw_url)
    plausible = bool(aid or doi or _article_location(host, parts.path)
                     or re.search(r"\b(?:preprint|paper|doi|arxiv)\b",
                                  _text(hit.get("title")) + " " + _text(hit.get("snippet")), re.I))
    publication = Publication(
        "arxiv" if aid else host, "", _text(hit.get("title")) or url, url,
        authors=[a.name for a in _schema_authors({"author": hit.get("authors")})],
        arxiv_id=aid, doi=doi, google_date=_text(hit.get("date")) or None,
        discovered_at=discovered_at.astimezone(dt.timezone.utc).isoformat(),
    )
    _set_pid(publication)
    if hit.get("resolution_error"):
        return Verification("unresolved", publication, reason="Google-Ziel-URL nicht aufgelöst")
    if parts.path == "/" and not parts.query:
        return Verification("ignored")
    try:
        final_url, html = fetch_html(url)
        page = _Page()
        page.feed(html)
        page.close()
    except (PageUnavailable, ValueError, AssertionError, RecursionError) as exc:
        reason = str(exc) if isinstance(exc, PageUnavailable) else "Ungültiges HTML"
        return Verification("unresolved", publication, reason=reason) if plausible else Verification("ignored")

    if _non_paper_url(final_url):
        return Verification("ignored", publication)
    if any(_kind(node) & {"NewsArticle", "SocialMediaPosting", "BlogPosting"}
           for block in page.jsonld for node in [block, *_list(block.get("@graph"))]
           if isinstance(node, dict)):
        return Verification("ignored", publication)
    canonical = _canonical_link(final_url, page.canonical) or canonical_url(final_url)
    if _non_paper_url(canonical):
        return Verification("ignored", publication)
    article = _primary_article(page, canonical)
    title = page.first("citation_title") or _text(article.get("headline") or article.get("name"))
    if not title or len(set(page.meta["citation_title"])) > 1:
        if plausible:
            return Verification("unresolved", publication, reason="Publikationsmetadaten fehlen oder sind mehrdeutig")
        return Verification("ignored", publication)

    authors = page.authors or _schema_authors(article)
    identifiers = [v.get("value") if isinstance(v, dict) else v for v in _list(article.get("identifier"))]
    doi_values = [page.first("citation_doi"), *identifiers, page.first("dc.identifier"), raw_url, canonical, final_url]
    doi = next((value for item in doi_values if (value := normalize_doi(_text(item)))), None)
    aid = aid or arxiv_id(page.first("citation_arxiv_id")) or arxiv_id(canonical) or arxiv_id(doi or "")
    publication.doi, publication.arxiv_id = doi, aid
    # Keep the publisher's canonical landing page alongside both identifiers.
    # arXiv URL variants have already been normalized to their abstract URL.
    publication.url = canonical
    publication.source = "arxiv" if arxiv_id(final_url) else (urlsplit(final_url).hostname or host)
    publication.title = title
    if authors:
        publication.authors = [a.name for a in authors]
    publication.categories = list(dict.fromkeys(page.categories))
    dates = [*page.meta["citation_publication_date"], *page.meta["citation_date"],
             *page.meta["citation_online_date"], _text(article.get("datePublished"))]
    publication.published = next((date for value in dates if (date := _date(value))), None)
    publication.venue = page.first("citation_journal_title", "citation_conference_title") or None
    _set_pid(publication)
    if not authors:
        return Verification("unresolved", publication, reason="Explizite Autorenangaben fehlen")
    statuses = {p.name: _author_status(p, authors, publication) for p in researchers if p.enabled}
    publication.matched_authors = [name for name, status in statuses.items() if status == "confirmed"]
    if publication.matched_authors:
        return Verification("confirmed", publication, tuple(publication.matched_authors))
    if "uncertain" in statuses.values():
        return Verification("unresolved", publication, reason="Autorenidentität oder Fachkategorie ungeklärt")
    return Verification("ignored", publication)


def _set_pid(publication: Publication) -> None:
    if publication.arxiv_id:
        publication.pid = f"arxiv:{publication.arxiv_id}"
    elif publication.doi:
        publication.pid = f"doi:{publication.doi}"
    else:
        publication.pid = f"url:{publication.url}"
