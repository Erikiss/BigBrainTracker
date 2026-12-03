"""Plan Google queries and retain each unfinished page with its search window."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass

from .config import ConfigError, Researcher
from .google import GoogleSearch
from .state import State


def _strings(name: str, defaults: list[str]) -> list[str]:
    value = os.getenv(name)
    if not value:
        return defaults
    try:
        items = json.loads(value)
    except ValueError:
        raise ConfigError(f"{name} muss ein JSON-Array von Strings enthalten.") from None
    if not isinstance(items, list) or not all(isinstance(s, str) and s.strip() for s in items):
        raise ConfigError(f"{name} muss ein JSON-Array nicht-leerer Strings sein.")
    return [s.strip() for s in items]


@dataclass(frozen=True)
class QueryTemplates:
    templates: list[str]
    domains: list[str]

    @classmethod
    def load(cls) -> "QueryTemplates":
        templates = _strings("SEARCH_QUERY_TEMPLATES", ['"{name}" site:{domain}', '"{name}"'])
        domains = _strings("SEARCH_DOMAINS", ["arxiv.org"])
        for template in templates:
            remainder = template.replace("{name}", "").replace("{domain}", "")
            if "{name}" not in template or "{" in remainder or "}" in remainder:
                raise ConfigError("Suchvorlagen benötigen {name} und erlauben zusätzlich {domain}.")
        if not templates or not any("{domain}" not in t or domains for t in templates):
            raise ConfigError("Die Suchkonfiguration ergibt keine Abfragen.")
        if any(not re.fullmatch(r"[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+", d) for d in domains):
            raise ConfigError("SEARCH_DOMAINS erwartet Domainnamen wie arxiv.org.")
        return cls(templates, domains)

    def queries(self, person: Researcher) -> Iterator[str]:
        names = [f'"{name}"' for name in person.query_names()]
        phrase = names[0] if len(names) == 1 else "(" + " OR ".join(names) + ")"
        queries = {}
        for template in self.templates:
            pattern = template.replace('"{name}"', "{name}")
            for domain in self.domains if "{domain}" in pattern else [""]:
                queries[pattern.format(name=phrase, domain=domain)] = None
        yield from queries


@dataclass(frozen=True)
class Window:
    key: str
    start: dt.date
    end: dt.date
    rolling: bool

    @classmethod
    def for_run(cls, today: dt.date, days: int, start: dt.date | None, end: dt.date | None) -> "Window":
        if (start is None) != (end is None) or (start and start > end):
            raise ConfigError("--start-date und --end-date gemeinsam in zeitlicher Reihenfolge angeben.")
        if not 1 <= days <= today.toordinal():
            raise ConfigError("--lookback-days liegt außerhalb des gültigen Datumsbereichs.")
        if start is None:
            if days == 1:
                return cls("rolling:" + today.isoformat(), today - dt.timedelta(days=1), today, True)
            start, end = today - dt.timedelta(days=days - 1), today
        return cls(f"{start}..{end}", start, end, False)


def plan(state: State, selected: list[Researcher], templates: QueryTemplates,
         window: Window, now: dt.datetime, client: GoogleSearch) -> list[dict]:
    selected_names = {r.name for r in selected}
    # Keep open checkpoints indefinitely. Finished queries prevent duplicate work
    # within the same plan/day; durable publication history lives separately.
    today = now.date().isoformat()
    state.queries = {
        key: task for key, task in state.queries.items()
        if task["status"] != "done" or task["window"] == window.key or task["planned_at"][:10] == today
    }
    previous = set(state.queries)
    current = set()
    rank = {}
    for person in selected:
        for query in templates.queries(person):
            rank[(person.name, query)] = len(rank)
            key = json.dumps([window.key, person.name, query], ensure_ascii=False)
            current.add(key)
            state.queries.setdefault(key, {
                "person": person.name, "query": query, "window": window.key,
                "start_date": window.start.isoformat(), "end_date": window.end.isoformat(),
                "planned_at": now.isoformat(), "rolling": window.rolling,
                "provider": client.provider, "cursor": client.first_cursor, "pages": 0,
                "organic_results": 0, "status": "queued",
            })
    tasks = []
    for key, task in state.queries.items():
        if key not in current and (task["status"] == "done" or task["person"] not in selected_names):
            continue
        if task["status"] != "done":
            # Google accepts historical bounds only at calendar-day precision.
            # A different result set or provider cannot share the old cursor.
            freeze = task["rolling"] and key in previous
            if freeze or task["provider"] != client.provider:
                task.update(provider=client.provider, cursor=client.first_cursor, pages=0,
                            organic_results=0, status="queued")
                task.pop("error", None)
                if freeze:
                    task["rolling"] = False
        tasks.append(task)
    # Old plans first; preserve the configured author/template order on ties.
    return sorted(tasks, key=lambda t: (t["planned_at"], rank.get((t["person"], t["query"]), -1)))
