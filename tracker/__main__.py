"""Run the daily Google publication search and render the tracker reports."""

from __future__ import annotations

import argparse
import datetime as dt
import os
import signal
import sys
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from threading import Event

from . import verification
from .config import ConfigError, Researcher, load_config
from .google import BudgetExhausted, GoogleSearch, ProviderPaused, SearchError
from .identity import arxiv_id, canonical_url, identity_keys, normalize_doi
from .model import Publication
from .report import RunStats, render_latest, render_report
from .search_plan import QueryTemplates, Window, plan
from .state import State


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="tracker", description="Publikationen über die Google-Websuche finden.")
    parser.add_argument("--config", default="researchers.yaml")
    parser.add_argument("--state", default="data/seen.json")
    parser.add_argument("--report", default="report.md")
    parser.add_argument("--title-file", default="report_title.txt")
    parser.add_argument("--latest", default="LATEST.md")
    parser.add_argument("--lookback-days", type=int, default=os.getenv("LOOKBACK_DAYS") or "1",
                        help="1 = letzte 24 Stunden, sonst Anzahl UTC-Kalendertage einschließlich heute")
    parser.add_argument("--start-date", type=dt.date.fromisoformat, help="Beginn eines Nachholfensters (JJJJ-MM-TT)")
    parser.add_argument("--end-date", type=dt.date.fromisoformat, help="Ende des Nachholfensters (einschließlich)")
    parser.add_argument("--only", default="", help="Nur diese Personen abfragen (kommagetrennt)")
    parser.add_argument("--dry-run", action="store_true", help="Bericht anzeigen, nichts schreiben")
    parser.add_argument("--check-config", action="store_true", help="Konfiguration offline validieren")
    return parser.parse_args(argv)


def _setting(name: str, default: int, minimum: int) -> int:
    try:
        value = int(os.getenv(name) or default)
    except ValueError:
        raise ConfigError(f"{name} muss eine ganze Zahl sein.") from None
    if value < minimum:
        raise ConfigError(f"{name} muss mindestens {minimum} sein.")
    return value


class Discoveries:
    """Verify against the whole watchlist, even during a single-author backfill."""

    def __init__(self, state: State, people: list[Researcher]):
        self.state = state
        self.people = people
        self.checked: dict[str, verification.Verification] = {}

    def process(self, hit: dict, person: str, now: dt.datetime) -> None:
        link = hit.get("link")
        url = canonical_url(link) if isinstance(link, str) else ""
        result = self.checked.get(url)
        if result is None:
            result = verification.verify(hit, self.people, now)
            if url and result.status != "unresolved":
                self.checked[url] = result

        publication = result.publication
        keys = list(identity_keys(publication)) if publication else []
        # A previously blocked DOI/arXiv result can now have a foreign byline,
        # or a provider may have replaced its former Google wrapper URL.
        for value in (url, hit.get("original_link")):
            if not isinstance(value, str) or not value:
                continue
            keys.append("url:" + canonical_url(value))
            if base := arxiv_id(value):
                keys.append("arxiv:" + base)
            if doi := normalize_doi(value):
                keys.append("doi:" + doi)
        candidates = self.state.candidates
        previous = [candidates.pop(key) for key in dict.fromkeys(keys) if key in candidates]
        if publication is None or not keys:
            return
        if previous:
            earliest = min(previous, key=lambda item: item["discovered_at"])
            if not publication.discovered_at or earliest["discovered_at"] < publication.discovered_at:
                publication.discovered_at = earliest["discovered_at"]
                publication.google_date = earliest.get("google_date")
        if result.status == "confirmed":
            self.state.record(publication, result.matched_names)
        elif result.status == "unresolved" and not self.state.is_seen(person, publication):
            names = {person}
            for item in previous:
                names.update(item["query_authors"])
            candidate = asdict(publication)
            candidate.update(published=publication.published.isoformat() if publication.published else None,
                             reason=result.reason, person=", ".join(sorted(names)), query_authors=sorted(names))
            candidates[keys[0]] = candidate


def scan(tasks: list[dict], client: GoogleSearch, discoveries: Discoveries,
         page_budget: int, checkpoint: Callable[[], None], stopped: Callable[[], bool]) -> tuple[bool, int]:
    budget_limited = False
    page_limited = 0
    for task in tasks:
        if task["status"] == "done":
            continue
        if task["rolling"]:
            dates = {}
        else:
            dates = {"start_date": dt.date.fromisoformat(task["start_date"]),
                     "end_date": dt.date.fromisoformat(task["end_date"])}
        for _ in range(page_budget):
            if stopped():
                return budget_limited, page_limited
            try:
                page = client.search(task["query"], task["cursor"], **dates)
                now = dt.datetime.now(dt.timezone.utc)
                for hit in page.results:
                    discoveries.process(hit, task["person"], now)
                # Resolve can fail after a successful SERP. Keep verified direct
                # links and retry the same cursor for the unresolved part.
                if page.page_error:
                    raise page.page_error
            except BudgetExhausted:
                task["status"] = "budget"
                budget_limited = True
                break
            except SearchError as error:
                task.update(status="failed", error=str(error))
                print(f'{task["person"]} · {task["query"]} · {error}', file=sys.stderr, flush=True)
                checkpoint()
                if isinstance(error, ProviderPaused):
                    return budget_limited, page_limited
                break

            task["pages"] += 1
            task["organic_results"] += len(page.results)
            task.pop("error", None)
            task.update(cursor=page.next_cursor, status="done" if page.next_cursor is None else "pending")
            checkpoint()
            if page.next_cursor is None:
                break
        else:
            task["status"] = "page_limit"
            page_limited += 1
        if budget_limited:
            break
    return budget_limited, page_limited


def run(args: argparse.Namespace, stopped: Callable[[], bool]) -> int:
    researchers = load_config(args.config)
    people = [person for person in researchers if person.enabled]
    templates = QueryTemplates.load()
    now = dt.datetime.now(dt.timezone.utc)
    window = Window.for_run(now.date(), args.lookback_days, args.start_date, args.end_date)
    client = GoogleSearch(os.getenv("SEARCH_PROVIDER") or "serpapi",
                          _setting("SEARCH_REQUEST_BUDGET", 1000, 0), _setting("SEARCH_RETRIES", 2, 0))
    page_budget = _setting("SEARCH_PAGE_BUDGET", 3, 1)
    if args.check_config:
        print(f"Konfiguration OK: {len(researchers)} Einträge, {len(people)} aktiv.")
        return 0
    selected = people
    if args.only:
        wanted = {name.strip().casefold() for name in args.only.split(",") if name.strip()}
        selected = [person for person in people if person.name.casefold() in wanted]
        if not selected or len(selected) != len(wanted):
            raise ConfigError("--only enthält einen unbekannten oder deaktivierten Namen.")

    state = State.load(args.state)
    tasks = plan(state, selected, templates, window, now, client)
    checkpoint = (lambda: None) if args.dry_run else state.save
    checkpoint()
    discoveries = Discoveries(state, people)
    budget_limited, page_limited = scan(tasks, client, discoveries, page_budget, checkpoint, stopped)

    open_tasks = [task for task in tasks if task["status"] != "done"]
    failed = sum(task["status"] == "failed" for task in open_tasks)
    windows = list(dict.fromkeys("letzte 24 Stunden" if task["rolling"] else
                                 f'{task["start_date"]} bis {task["end_date"]}' for task in tasks))
    description = ", ".join(windows[:3]) or window.key
    if len(windows) > 3:
        description += f" und {len(windows) - 3} weitere Nachholfenster"
    labels = {"queued": "ausstehend", "pending": "weitere Seiten", "page_limit": "Seitenlimit",
              "budget": "Request-Budget", "failed": "Fehler"}
    examples = sorted(open_tasks, key=lambda task: task["status"] != "failed")[:3]
    stats = RunStats(
        provider=client.provider, window=description, planned_authors=len(selected),
        completed_authors=len(selected) - len({task["person"] for task in open_tasks}),
        planned_queries=len(tasks), open_queries=len(open_tasks), failed_queries=failed,
        page_limited=page_limited, api_calls=client.calls, request_budget=client.request_budget,
        budget_limited=budget_limited, interrupted=stopped(),
        open_examples=tuple(f'{t["query"]} · {t.get("error") or labels[t["status"]]}' for t in examples),
        empty_queries=sum(t["status"] == "done" and t["organic_results"] == 0 for t in tasks),
    )
    pending = state.pending_publications()
    by_person: dict[str, list[Publication]] = defaultdict(list)
    for pub in pending:
        by_person[pub.matched_authors[0]].append(pub)
    by_name = {r.name: r for r in researchers}
    findings = [(by_name.get(name) or Researcher(name), sorted(pubs, key=lambda p: p.title.casefold()))
                for name, pubs in sorted(by_person.items(), key=lambda item: item[0].casefold())]
    candidates = sorted(state.candidates.values(), key=lambda c: c["discovered_at"], reverse=True)
    title, body = render_report(findings, now.date(), stats, candidates)
    if args.dry_run:
        print(f"# {title}\n\n{body}")
    else:
        latest = render_latest(title, body, dt.datetime.now(dt.timezone.utc))
        Path(args.latest).write_text(latest, encoding="utf-8")
        if pending:
            Path(args.report).write_text(body, encoding="utf-8")
            Path(args.title_file).write_text(title + "\n", encoding="utf-8")
            state.acknowledge(pending)
        else:
            Path(args.report).unlink(missing_ok=True)
            Path(args.title_file).unlink(missing_ok=True)
        state.save()
        print(f"{title} · {len(open_tasks)} Abfragen offen · {client.calls} API-Aufrufe.")
    return 1 if failed or stopped() else 0


def main(argv: list[str] | None = None, *, stopped: Callable[[], bool] = lambda: False) -> int:
    try:
        return run(parse_args(argv), stopped)
    except (ValueError, OSError) as exc:
        print(f"Tracker: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    stop = Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    raise SystemExit(main(stopped=stop.is_set))
