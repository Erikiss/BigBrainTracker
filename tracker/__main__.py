"""Einstiegspunkt: python -m tracker

Fragt arXiv und OpenAlex für alle aktiven Personen aus researchers.yaml ab,
vergleicht mit dem gespeicherten Zustand (data/seen.json) und schreibt bei
neuen Publikationen report.md / report_title.txt / LATEST.md. Der Zustand wird
nach jeder Person gesichert; Issues erstellt anschließend tracker.publish.

Exit-Code 0: vollständig oder planmäßig pausiert (Rate-Limit).
Exit-Code 1: einzelne Abrufe sind fehlgeschlagen – der Fortschritt ist trotzdem
gespeichert und soll committet werden.
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from . import arxiv, http, openalex
from .config import Researcher, load_config
from .report import (
    Findings, deduplicate_findings, render_latest, render_report, split_reports,
)
from .state import State

_SOURCE_MODULES = {"arxiv": arxiv, "openalex": openalex}

# Nach so vielen Fehlern in Folge gilt die Quelle als gestört. Ohne diese Grenze
# liefe ein Ausfall (Timeouts x Wiederholungen x Personen) über Stunden.
MAX_CONSECUTIVE_ERRORS = 3


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, ""))
    except ValueError:
        return default


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="tracker",
        description="Täglicher Publikations-Check für die BigBrains-Liste.",
    )
    parser.add_argument("--config", default="researchers.yaml")
    parser.add_argument("--state", default="data/seen.json")
    parser.add_argument("--report", default="report.md")
    parser.add_argument("--title-file", default="report_title.txt")
    parser.add_argument("--latest", default="LATEST.md")
    parser.add_argument("--lookback-days", type=int,
                        default=_env_int("LOOKBACK_DAYS", 14),
                        help="Suchfenster arXiv in Tagen (Standard: 14 bzw. $LOOKBACK_DAYS)")
    parser.add_argument("--openalex-lookback-days", type=int,
                        default=_env_int("OPENALEX_LOOKBACK_DAYS", 45),
                        help="Suchfenster OpenAlex in Tagen (Standard: 45, wegen Indexierungsverzug)")
    parser.add_argument("--only", default="",
                        help="Kommagetrennte Namensliste – nur diese Personen abfragen (für Tests)")
    parser.add_argument("--ignore-pause", action="store_true",
                        default=os.environ.get("IGNORE_PAUSE", "").lower() == "true",
                        help="Gespeicherte Wartezeiten ignorieren (z. B. nach neuem API-Schlüssel)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Nichts schreiben, Report auf stdout ausgeben")
    parser.add_argument("--check-config", action="store_true",
                        help="Nur die Konfiguration validieren und beenden")
    return parser.parse_args(argv)


@dataclass
class ScanResult:
    ok: int = 0
    failed: int = 0
    errors: int = 0
    paused_until: dt.datetime | None = None


def _scan_source(source: str, module: ModuleType, candidates: list[Researcher],
                 cutoff: dt.date, state: State, today: dt.date, *,
                 scoped: bool, checkpoint: Callable[[], None]) -> ScanResult:
    """Eine Quelle ab dem gespeicherten Cursor abfragen.

    Nach jeder Person werden Funde und Fortschritt gemeinsam gesichert.
    ``scoped`` (--only) lässt Cursor und Zweitversuche der regulären Läufe stehen.
    """
    result = ScanResult()
    by_name = {person.name: person for person in candidates}
    retry: list[str] = []
    rotation = candidates
    if not scoped:
        retry = [name for name in state.retry.get(source, []) if name in by_name]
        state.retry[source] = retry
        names = list(by_name)
        cursor = state.scan_cursors.get(source)
        start = names.index(cursor) if cursor in by_name else 0
        rotation = [
            person for person in candidates[start:] + candidates[:start]
            if person.name not in retry
        ]
    queue = [(by_name[name], True) for name in retry]
    queue += [(person, False) for person in rotation]

    consecutive_errors = 0
    for index, (person, is_retry) in enumerate(queue):

        def advance(failed: bool = False) -> None:
            """Person abhaken; nach einem Fehler genau einen Zweitversuch vormerken."""
            if scoped:
                return
            if is_retry:
                retry.remove(person.name)
                return
            if failed:
                retry.append(person.name)
            if index + 1 < len(queue):
                state.scan_cursors[source] = queue[index + 1][0].name
            else:
                state.scan_cursors.pop(source, None)

        label = f"[{source} {index + 1}/{len(queue)}] {person.name}"
        try:
            publications = module.fetch(person, cutoff)
        except http.SourcePausedError as exc:
            result.failed += 1
            wait = module.PAUSE_SECONDS if exc.retry_after is None else exc.retry_after
            result.paused_until = state.pause(source, wait, _utcnow())
            if not isinstance(exc, http.RateLimitError):
                # 403 kann an der einzelnen Abfrage liegen -> darf nicht dauerhaft blockieren.
                advance(failed=True)
            elif not scoped and not is_retry:
                state.scan_cursors[source] = person.name  # nicht abgefragt -> hier weiter
            checkpoint()
            print(
                f"WARNUNG {label}: {exc}; Quelle pausiert bis "
                f"{result.paused_until:%Y-%m-%d %H:%M:%S} UTC.",
                file=sys.stderr, flush=True,
            )
            break
        except Exception as exc:  # noqa: BLE001 – eine Person darf den Lauf nicht stoppen
            result.failed += 1
            result.errors += 1
            consecutive_errors += 1
            advance(failed=True)
            checkpoint()
            print(f"WARNUNG {label}: {exc}", file=sys.stderr, flush=True)
            if consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
                print(
                    f"WARNUNG [{source}]: {consecutive_errors} Fehler in Folge, "
                    "Quelle für diesen Lauf abgebrochen.",
                    file=sys.stderr, flush=True,
                )
                break
        else:
            result.ok += 1
            consecutive_errors = 0
            count = state.record(person.name, publications, today)
            advance()
            checkpoint()
            print(f"{label}: {count} neu", flush=True)
    return result


def _pending_findings(state: State, researchers: list[Researcher]) -> Findings:
    """Vorgemerkte Funde (auch aus abgebrochenen Läufen) nach Person gruppieren."""
    known = {person.name: person for person in researchers}
    grouped: Findings = []
    for name in sorted({item.person for item in state.pending}, key=str.casefold):
        publications = [item.publication for item in state.pending if item.person == name]
        publications.sort(key=lambda p: (p.published, p.pid), reverse=True)
        grouped.append((known.get(name) or Researcher(name), publications))
    # Gesehen gilt weiterhin je Person; gemeinsame Arbeiten nur einmal anzeigen.
    return deduplicate_findings(grouped)


def _partial_note(paused: dict[str, dt.datetime], errors: int, dry_run: bool) -> str:
    lines = []
    if paused:
        sources = ", ".join(
            f"{source} (Wartezeit bis {until:%Y-%m-%d %H:%M} UTC)"
            for source, until in sorted(paused.items())
        )
        lines.append(f"Wegen einer Zugriffsbeschränkung nicht vollständig durchsucht: {sources}.")
    if errors:
        lines.append(f"{errors} Quellenabruf(e) sind fehlgeschlagen.")
    if not lines:
        return ""
    lines.append(
        "Der Fortschritt wurde nicht gespeichert." if dry_run else
        "Ein späterer Lauf setzt die Abfrage an der offenen Stelle fort."
    )
    suffix = " (Dry-Run)" if dry_run else ""
    return f"\n\n> **Teilweise Abfrage{suffix}:** {' '.join(lines)}\n"


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    researchers = load_config(args.config)
    enabled = [researcher for researcher in researchers if researcher.enabled]

    if args.check_config:
        print(f"Konfiguration OK: {len(researchers)} Einträge, {len(enabled)} aktiv.")
        return 0

    if args.only:
        wanted = {name.strip().casefold() for name in args.only.split(",") if name.strip()}
        enabled = [researcher for researcher in enabled if researcher.name.casefold() in wanted]

    today = dt.date.today()
    cutoffs = {
        "arxiv": today - dt.timedelta(days=args.lookback_days),
        "openalex": today - dt.timedelta(days=args.openalex_lookback_days),
    }
    state = State.load(args.state)

    def checkpoint() -> None:
        if not args.dry_run:
            state.save()

    results: list[ScanResult] = []
    paused: dict[str, dt.datetime] = {}
    for source, module in _SOURCE_MODULES.items():
        candidates = [person for person in enabled if source in person.sources]
        if not candidates:
            if not args.only:
                state.scan_cursors.pop(source, None)
                state.retry.pop(source, None)
            continue
        waiting_until = state.pause_end(source, _utcnow())
        if waiting_until and not args.ignore_pause:
            paused[source] = waiting_until
            print(f"[{source}] Wartezeit bis {waiting_until:%Y-%m-%d %H:%M:%S} UTC – "
                  "in diesem Lauf nicht abgefragt.", flush=True)
            continue
        state.paused_until.pop(source, None)
        result = _scan_source(source, module, candidates, cutoffs[source], state, today,
                              scoped=bool(args.only), checkpoint=checkpoint)
        results.append(result)
        if result.paused_until:
            paused[source] = result.paused_until

    errors = sum(result.errors for result in results)
    findings = _pending_findings(state, researchers)
    total = sum(len(publications) for _, publications in findings)
    print(
        f"Fertig: {total} neue Publikation(en) bei {len(findings)} Person(en); "
        f"Quellen-Abrufe ok={sum(result.ok for result in results)}, "
        f"fehlgeschlagen={sum(result.failed for result in results)}.",
        flush=True,
    )

    if findings:
        title, body = render_report(findings, today,
                                    args.lookback_days, args.openalex_lookback_days)
        body += _partial_note(paused, errors, args.dry_run)
        if args.dry_run:
            print(f"\n--- REPORT (dry-run) ---\n# {title}\n\n{body}")
        else:
            Path(args.report).write_text(body, encoding="utf-8")
            Path(args.title_file).write_text(title + "\n", encoding="utf-8")
            Path(args.latest).write_text(render_latest(title, body, _utcnow()), encoding="utf-8")
            # Zuletzt und in einem Schritt: Funde -> versandfertige Reports.
            state.reports.extend(split_reports(title, body))
            state.pending.clear()
    state.prune(today)
    checkpoint()

    if errors:
        print(f"{errors} Quellenabruf(e) fehlgeschlagen – Lauf wird als unvollständig "
              f"markiert{'' if args.dry_run else ', der Fortschritt ist gespeichert'}.",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
