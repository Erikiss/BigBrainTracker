"""Persistenter Zustand: Sichtungen, Scan-Fortschritt und offene Meldungen."""

from __future__ import annotations

import datetime as dt
import json
import math
import os
from dataclasses import asdict, dataclass
from pathlib import Path

from .model import Publication

KEEP_DAYS = 400
MAX_PAUSE = dt.timedelta(days=7)  # Schutz vor unsinnigen Retry-After-Angaben


def _entry_date(value: str, fallback: dt.date) -> dt.date:
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        return fallback


def _str_map(raw: object) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    return {
        key: value for key, value in raw.items()
        if isinstance(key, str) and isinstance(value, str)
    }


@dataclass
class PendingPublication:
    """Gefunden und als gesehen markiert, aber noch in keinem Report."""

    person: str
    publication: Publication

    def to_json(self) -> dict:
        data = asdict(self.publication)
        data["published"] = self.publication.published.isoformat()
        return {"person": self.person, "publication": data}

    @classmethod
    def from_json(cls, raw: dict) -> "PendingPublication":
        data = dict(raw["publication"])
        data["published"] = dt.date.fromisoformat(data["published"])
        return cls(raw["person"], Publication(**data))


@dataclass
class QueuedReport:
    """Fertiger Report, dessen Issue noch nicht bestätigt ist."""

    id: str
    title: str
    body: str


class State:
    """Alles, was einen Lauf überdauern muss, in genau einer Datei.

    ``entries``       "Person|Publikations-Schlüssel" -> Datum der ersten Sichtung
    ``scan_cursors``  Quelle -> nächste noch nicht abgefragte Person
    ``retry``         Quelle -> Personen, deren Abruf fehlschlug (ein Zweitversuch)
    ``paused_until``  Quelle -> UTC-Zeitpunkt, vor dem nicht angefragt wird
    ``pending``       Funde, die noch in keinem Report stehen
    ``reports``       Reports, deren Issue noch nicht bestätigt ist

    Sichtung, Fund und Cursor werden gemeinsam atomar geschrieben. Eine
    Publikation kann deshalb nicht als gesehen gelten, ohne gemeldet zu werden.
    """

    def __init__(self, path: str | Path, entries: dict[str, str] | None = None,
                 scan_cursors: dict[str, str] | None = None):
        self.path = Path(path)
        self.entries: dict[str, str] = dict(entries or {})
        self.scan_cursors: dict[str, str] = dict(scan_cursors or {})
        self.retry: dict[str, list[str]] = {}
        self.paused_until: dict[str, str] = {}
        self.pending: list[PendingPublication] = []
        self.reports: list[QueuedReport] = []

    @classmethod
    def load(cls, path: str | Path) -> "State":
        file_path = Path(path)
        if not file_path.exists():
            return cls(file_path)
        data = json.loads(file_path.read_text(encoding="utf-8"))
        entries = data.get("entries")
        state = cls(
            file_path,
            entries if isinstance(entries, dict) else {},
            _str_map(data.get("scan_cursors")),
        )
        state.paused_until = _str_map(data.get("paused_until"))
        retry = data.get("retry")
        if isinstance(retry, dict):
            state.retry = {
                source: [name for name in names if isinstance(name, str)]
                for source, names in retry.items() if isinstance(names, list)
            }
        # Bewusst ohne Fehlertoleranz: Offene Meldungen still zu verwerfen
        # wäre schlimmer als ein sichtbar roter Lauf.
        state.pending = [PendingPublication.from_json(raw) for raw in data.get("pending", [])]
        state.reports = [QueuedReport(**raw) for raw in data.get("reports", [])]
        return state

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 3,
            "entries": dict(sorted(self.entries.items())),
            "scan_cursors": dict(sorted(self.scan_cursors.items())),
            "retry": {source: names for source, names in sorted(self.retry.items()) if names},
            "paused_until": dict(sorted(self.paused_until.items())),
            "pending": [item.to_json() for item in self.pending],
            "reports": [asdict(report) for report in self.reports],
        }
        temporary = self.path.with_name(self.path.name + ".tmp")
        temporary.write_text(
            json.dumps(payload, indent=1, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, self.path)  # Abbruch hinterlässt nie eine halbe Datei

    def pause(self, source: str, seconds: float, now: dt.datetime) -> dt.datetime:
        """Quelle bis ``now + seconds`` sperren; gibt den Zeitpunkt zurück."""
        wait = min(dt.timedelta(seconds=math.ceil(seconds)), MAX_PAUSE) \
            if seconds < MAX_PAUSE.total_seconds() else MAX_PAUSE
        until = now.astimezone(dt.timezone.utc) + wait
        if until.microsecond:
            until = until.replace(microsecond=0) + dt.timedelta(seconds=1)
        self.paused_until[source] = until.isoformat().replace("+00:00", "Z")
        return until

    def pause_end(self, source: str, now: dt.datetime) -> dt.datetime | None:
        """Ende einer noch laufenden Wartezeit, sonst ``None``."""
        try:
            until = dt.datetime.fromisoformat(
                self.paused_until.get(source, "").replace("Z", "+00:00")
            )
        except ValueError:
            return None
        if until.tzinfo is None:
            until = until.replace(tzinfo=dt.timezone.utc)
        return until if until > now else None

    @staticmethod
    def _keys(person_name: str, publication: Publication) -> tuple[str, ...]:
        keys = [f"{person_name}|{publication.pid}"]
        if publication.title_id:
            keys.append(f"{person_name}|title:{publication.title_id}")
        return tuple(keys)

    def is_seen(self, person_name: str, publication: Publication) -> bool:
        return any(key in self.entries for key in self._keys(person_name, publication))

    def mark_seen(self, person_name: str, publication: Publication, day: dt.date) -> None:
        for key in self._keys(person_name, publication):
            self.entries.setdefault(key, day.isoformat())

    def record(self, person_name: str, publications: list[Publication], day: dt.date) -> int:
        """Neue Publikationen als gesehen markieren und zur Meldung vormerken."""
        count = 0
        for publication in sorted(publications, key=lambda p: (p.published, p.pid), reverse=True):
            if self.is_seen(person_name, publication):
                continue  # schon gemeldet oder gleiche Arbeit aus zweiter Quelle
            self.mark_seen(person_name, publication, day)
            self.pending.append(PendingPublication(person_name, publication))
            count += 1
        return count

    def prune(self, today: dt.date, keep_days: int = KEEP_DAYS) -> None:
        cutoff = today - dt.timedelta(days=keep_days)
        self.entries = {
            key: value
            for key, value in self.entries.items()
            if _entry_date(value, today) >= cutoff
        }
