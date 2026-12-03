"""Markdown-Bericht für die Google-Websuche, GitHub Issues und LATEST.md."""

from __future__ import annotations

import datetime as dt
import html
import re
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

from .config import Researcher
from .model import Publication

Findings = list[tuple[Researcher, list[Publication]]]
_MAX_CANDIDATES = 10


@dataclass(frozen=True)
class RunStats:
    provider: str
    window: str
    planned_authors: int
    completed_authors: int
    planned_queries: int
    open_queries: int
    failed_queries: int
    page_limited: int
    api_calls: int
    request_budget: int
    budget_limited: bool = False
    empty_queries: int | None = None
    interrupted: bool = False
    open_examples: tuple[str, ...] = ()


def _text(value: str) -> str:
    """Keep external metadata on one line and literal in GitHub Markdown."""
    line = html.escape(" ".join(value.split()), quote=False)
    return re.sub(r"([\\\[\]*_`~])", r"\\\1", line).replace("@", "&#64;")


def _paper_link(title: str, url: str) -> str:
    label = _text(title or "Ohne Titel")
    try:
        parts = urlsplit(url)
        if parts.scheme in {"http", "https"} and parts.hostname:
            return f"[{label}]({quote(url, safe=':/?&#=%+@,;')})"
    except ValueError:
        pass  # A malformed result can still be displayed by title.
    return label


def _format_publication(publication: Publication) -> str:
    source = "arXiv" if publication.source.casefold() == "arxiv" else publication.source
    details = [source]
    if publication.venue and publication.venue != source:
        details.append(publication.venue)
    if publication.arxiv_id:
        details.append(f"arXiv {publication.arxiv_id}")
    if publication.doi:
        details.append(f"DOI {publication.doi}")
    link = _paper_link(publication.title, publication.url)
    lines = [f"- {link} — {' · '.join(_text(part) for part in details)}"]
    if len(publication.matched_authors) > 1:
        names = ", ".join(sorted(publication.matched_authors, key=str.casefold))
        lines.append(f"  Beobachtete Mitautoren **{_text(names)}**")
    published = publication.published.isoformat() if publication.published else "unbekannt"
    google_date = _text(publication.google_date) if publication.google_date else "unbekannt"
    discovered = _text(publication.discovered_at) if publication.discovered_at else "unbekannt"
    lines.append(f"  Publikationsdatum {published} · Google-Datumsangabe {google_date} · Entdeckt {discovered}")
    return "  \n".join(lines)


def render_report(findings: Findings, run_date: dt.date, stats: RunStats,
                  candidates: list[dict]) -> tuple[str, str]:
    """Format confirmed, globally deduplicated works and the outstanding candidates."""
    total = sum(len(publications) for _, publications in findings)
    title = f"🧠 Neu gefundene Veröffentlichungen ({total}) – {run_date.isoformat()}"
    provider = {"serpapi": "SerpApi", "searchapi": "SearchApi.io"}.get(stats.provider, stats.provider)
    lines = [
        f"Google-Websuche über **{_text(provider)}** · Suchfenster **{_text(stats.window)}**",
        "",
        f"- Vollständig abgefragte Personen **{stats.completed_authors} von {stats.planned_authors}**",
        f"- Offene Abfragen **{stats.open_queries} von {stats.planned_queries}** · "
        f"davon mit Fehler **{stats.failed_queries}**",
        f"- Erreichte Seitenlimits **{stats.page_limited}** · "
        f"API-Aufrufe einschließlich Wiederholungen **{stats.api_calls} von {stats.request_budget}**",
    ]
    if stats.empty_queries is not None:
        lines.append(f"- Erfolgreiche Abfragen ohne organische Treffer **{stats.empty_queries}**")
    lines.append(f"- Neu bestätigte Veröffentlichungen **{total}** · Ungeklärte Kandidaten **{len(candidates)}**")
    if stats.budget_limited:
        lines.extend(["", "Das Request-Budget ist ausgeschöpft. Ausstehende Abfragen bleiben offen."])
    if stats.interrupted:
        lines.extend(["", "Der Suchlauf wurde vorzeitig unterbrochen. Der nächste Lauf setzt offene Abfragen fort."])
    if stats.open_queries:
        if stats.open_examples:
            lines.extend(["", "### Offene Abfragen", ""])
            lines.extend(f"- {_text(example)}" for example in stats.open_examples[:3])
        lines.extend(["", "Der vollständige Abfragestand steht im Suchzustand (Standardpfad `data/seen.json`)."])
    if stats.planned_queries and not stats.open_queries:
        lines.extend(["", "Alle geplanten Abfragen abgeschlossen. Google kann weitere Veröffentlichungen übersehen."])

    for researcher, publications in findings:
        if not publications:
            continue
        category_note = f" _({_text(', '.join(researcher.categories))})_" if researcher.categories else ""
        lines.extend(["", f"### {_text(researcher.name)}{category_note}", ""])
        lines.extend(_format_publication(publication) for publication in publications)

    if candidates:
        lines.extend(["", "### Ungeklärte Kandidaten", ""])
        for item in candidates[:_MAX_CANDIDATES]:
            link = _paper_link(item["title"], item["url"])
            lines.append(f"- {link} · {_text(item['person'])} · {_text(item['reason'])}")
        if len(candidates) > _MAX_CANDIDATES:
            lines.extend(["", f"Auszug mit {_MAX_CANDIDATES} von {len(candidates)} Kandidaten. "
                          "Der Suchzustand enthält die vollständige Liste."])
    return title, "\n".join(lines).rstrip() + "\n"


def render_latest(title: str, body: str, generated_at: dt.datetime) -> str:
    stamp = generated_at.astimezone(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return f"# {title}\n\n_Letzter Suchlauf am {stamp}._\n\n{body}"
