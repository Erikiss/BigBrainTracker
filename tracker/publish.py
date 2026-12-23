"""Offene Reports als GitHub-Issues veröffentlichen: python -m tracker.publish

Liest die Warteschlange aus data/seen.json und entfernt einen Report erst, wenn
sein Issue nachweislich existiert. Jeder Report trägt eine unsichtbare Kennung;
bricht ein Lauf zwischen Issue und Bestätigung ab, erkennt der nächste das
vorhandene Issue daran wieder und legt kein zweites an.
"""

from __future__ import annotations

import argparse
import subprocess
import sys

from .report import report_marker
from .state import State

LABEL = "publikationen"
TIMEOUT_SECONDS = 60


def _gh(*args: str, stdin: str | None = None) -> str:
    result = subprocess.run(
        ["gh", *args], input=stdin, capture_output=True,
        text=True, encoding="utf-8", timeout=TIMEOUT_SECONDS,
    )
    if result.returncode:
        raise RuntimeError(f"gh {args[0]} {args[1]}: {result.stderr.strip() or result.returncode}")
    return result.stdout


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tracker.publish")
    parser.add_argument("--state", default="data/seen.json")
    args = parser.parse_args(argv)

    state = State.load(args.state)
    if not state.reports:
        print("Keine offenen Reports.")
        return 0

    try:
        # Listen-Endpunkt statt Suche: Der Suchindex hinkt neuen Issues hinterher.
        existing = _gh("api", "repos/{owner}/{repo}/issues?state=all&per_page=100",
                       "--jq", '.[].body // ""')
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(f"FEHLER: Vorhandene Issues nicht lesbar, Reports bleiben offen: {exc}",
              file=sys.stderr)
        return 1

    try:
        _gh("label", "create", LABEL, "--color", "1D76DB",
            "--description", "Automatische Publikations-Updates", "--force")
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(f"WARNUNG Label: {exc}", file=sys.stderr)

    failed = 0
    for report in list(state.reports):
        if report_marker(report.id) in existing:
            print(f"Bereits veröffentlicht: {report.title}")
        else:
            try:
                url = _gh("issue", "create", "--title", report.title,
                          "--body-file", "-", "--label", LABEL, stdin=report.body).strip()
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                failed += 1
                print(f"FEHLER: Report bleibt offen ({report.title}): {exc}", file=sys.stderr)
                continue
            print(f"Issue erstellt: {url}")
        state.reports.remove(report)
        state.save()
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
