"""Google organic web search through one selected API per run."""

from __future__ import annotations

import datetime as dt
import os
import re
import time
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

import requests

from . import http


class SearchError(RuntimeError):
    """The current page could not be retrieved. Safe to log and persist."""


class ProviderPaused(SearchError):
    """Credentials, quota or rate limit prevent further searches this run."""


class BudgetExhausted(SearchError):
    """No more API requests are available this run."""


@dataclass
class SearchPage:
    results: list[dict]
    next_cursor: int | None
    page_error: SearchError | None = None


PERIODS = {"last_day": "d", "last_week": "w", "last_month": "m", "last_year": "y"}


def _organic(payload: dict) -> list[dict]:
    metadata = payload.get("search_metadata", {})
    information = payload.get("search_information", {})
    if not isinstance(metadata, dict) or not isinstance(information, dict):
        raise SearchError("Ungültige Suchmetadaten")
    status = metadata.get("status")
    if status not in (None, "Success"):
        raise SearchError("Suchanbieter meldet eine unvollständige oder fehlgeschlagene Suche")
    if payload.get("error"):
        # Successful empty pages can carry a top-level notice in the error field.
        empty = (str(information.get("organic_results_state", "")).casefold() == "fully empty"
                 or information.get("total_results") == 0
                 or re.fullmatch(r"(?:no results found|google (?:did not|didn't|hasn't) "
                                 r"(?:return|returned) any results(?: for this query)?)\.?",
                                 str(payload["error"]), re.IGNORECASE))
        if status == "Success" and not payload.get("organic_results") and empty:
            return []
        raise SearchError("Suchanbieter meldet einen API-Fehler")
    rows = payload.get("organic_results", [] if status == "Success" else None)
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise SearchError("Ungültige organische Suchergebnisse")
    return [{key: row[key] for key in ("title", "link", "snippet", "date", "source", "authors", "link_token")
             if key in row} for row in rows]


def _redirect(link: str) -> bool:
    try:
        parts = urlsplit(link)
    except (TypeError, ValueError):
        return False
    host = (parts.hostname or "").removeprefix("www.")
    return bool(re.fullmatch(r"google\.(?:com|[a-z]{2}|(?:com|co)\.[a-z]{2})", host)) and parts.path in ("/goto", "/url")


def _check_links(rows: list[dict]) -> None:
    for row in rows:
        row.pop("link_token", None)
        link = row.get("link")
        if not isinstance(link, str) or not _redirect(link):
            continue
        # Older /url links contain a plain HTTP(S) destination; /goto is encrypted.
        parts = urlsplit(link)
        params = parse_qs(parts.query)
        for name in ("q", "url"):
            target = params.get(name, [""])[0]
            if parts.path == "/url" and target.startswith(("https://", "http://")):
                row.setdefault("original_link", link)
                row["link"] = target
                break
        else:
            row.setdefault("resolution_error", "Google-Weiterleitung ohne bestätigte Ziel-URL")


class _SerpApi:
    endpoint = "https://serpapi.com/search.json"
    secret = "SERPAPI_API_KEY"
    first_cursor = 0

    @staticmethod
    def page(client, query, cursor, period, dates):
        tbs = f"cdr:1,cd_min:{dates[0]},cd_max:{dates[1]}" if dates else f"qdr:{PERIODS[period]}"
        payload = client._request("GET", params={"engine": "google", "q": query, "start": cursor,
                                                 "tbs": tbs, "api_key": client._key})
        rows = _organic(payload)
        pagination = payload.get("serpapi_pagination", {})
        if not isinstance(pagination, dict):
            raise SearchError("Ungültige SerpApi-Pagination")
        next_url = pagination.get("next") or pagination.get("next_link")
        next_cursor = None
        if next_url:
            try:
                next_cursor = int(parse_qs(urlsplit(next_url).query)["start"][0])
            except (AttributeError, TypeError, ValueError, KeyError):
                raise SearchError("Ungültiger SerpApi-Seitenoffset") from None
            if next_cursor <= cursor:
                raise SearchError("SerpApi-Seitenoffset macht keinen Fortschritt")
        return SearchPage(rows, next_cursor)


class _SearchApi:
    endpoint = "https://www.searchapi.io/api/v1/search"
    secret = "SEARCHAPI_API_KEY"
    first_cursor = 1

    @staticmethod
    def page(client, query, cursor, period, dates):
        filters = ({"time_period_min": dates[0], "time_period_max": dates[1]} if dates
                   else {"time_period": period})
        payload = client._request("GET", params={"engine": "google", "q": query, "page": cursor, **filters})
        rows = _organic(payload)
        pagination = payload.get("pagination", {})
        if not isinstance(pagination, dict):
            raise SearchError("Ungültige SearchApi-Pagination")
        pending = [row for row in rows if row.get("link_token")]
        page_error = None
        for offset in range(0, len(pending), 25):
            page_error = _SearchApi.resolve(client, pending[offset:offset + 25])
            if page_error:
                for row in pending[offset + 25:]:
                    row["resolution_error"] = str(page_error)
                break
        return SearchPage(rows, cursor + 1 if pagination.get("next") else None, page_error)

    @staticmethod
    def resolve(client, rows) -> SearchError | None:
        # The Resolve API preserves input order and distinguishes permanent errors
        # from rows that can be requested again after retry_after seconds.
        for row in rows:
            row["resolution_error"] = "SearchApi konnte die Weiterleitung nicht auflösen"
        for attempt in range(client.retries + 1):
            try:
                body = {"engine": "google_resolve", "results": [{"link_token": row["link_token"]} for row in rows]}
                payload = client._request("POST", json=body)
            except SearchError as exc:
                for row in rows:
                    row["resolution_error"] = str(exc)
                return exc
            resolved = payload.get("results")
            if (not isinstance(resolved, list) or len(resolved) != len(rows)
                    or not all(isinstance(item, dict) for item in resolved)):
                return SearchError("Ungültige SearchApi-Resolve-Antwort")
            pending = []
            for row, result in zip(rows, resolved):
                if result.get("error"):
                    continue
                if result.get("link_token"):
                    pending.append(row)
                elif isinstance(result.get("link"), str) and result["link"].startswith(("https://", "http://")):
                    if isinstance(row.get("link"), str) and row["link"] != result["link"]:
                        row["original_link"] = row["link"]
                    row["link"] = result["link"]
                    row.pop("resolution_error")
                else:
                    pending.append(row)
            if not pending:
                return None
            if client.calls >= client.request_budget:
                return BudgetExhausted("API-Request-Budget bei Weiterleitung erreicht")
            if attempt == client.retries:
                return SearchError("SearchApi-Weiterleitung weiterhin ausstehend")
            delay = payload.get("retry_after", 2 ** attempt)
            if not isinstance(delay, (int, float)) or not 0 <= delay <= http.MAX_RETRY_AFTER_SECONDS:
                return SearchError("SearchApi-Weiterleitung übersteigt Wartebudget")
            rows = pending
            time.sleep(delay)


class GoogleSearch:
    def __init__(self, provider: str, request_budget: int, retries: int = 2):
        adapters = {"serpapi": _SerpApi, "searchapi": _SearchApi}
        if provider not in adapters:
            raise ValueError("SEARCH_PROVIDER muss serpapi oder searchapi sein")
        if request_budget < 0 or retries < 0:
            raise ValueError("Request-Budget und Wiederholungen müssen mindestens 0 sein")
        self.provider = provider
        self._adapter = adapters[provider]
        self.first_cursor = self._adapter.first_cursor
        self._key = os.environ.get(self._adapter.secret, "").strip()
        self.calls = 0
        self.request_budget = request_budget
        self.retries = retries
        self._session = requests.Session()
        self._session.headers["User-Agent"] = http.USER_AGENT
        if provider == "searchapi" and self._key:
            self._session.headers["Authorization"] = f"Bearer {self._key}"

    def search(self, query: str, cursor: int, *, period: str = "last_day",
               start_date: dt.date | None = None, end_date: dt.date | None = None) -> SearchPage:
        if (start_date is None) != (end_date is None) or (start_date and start_date > end_date):
            raise ValueError("Für eine historische Suche Start- und Enddatum in Reihenfolge angeben")
        if cursor < self.first_cursor or (not start_date and period not in PERIODS):
            raise ValueError("Ungültiger Cursor oder Zeitraum für die Google-Suche")
        dates = (start_date.strftime("%m/%d/%Y"), end_date.strftime("%m/%d/%Y")) if start_date else None
        page = self._adapter.page(self, query, cursor, period, dates)
        _check_links(page.results)
        return page

    def _request(self, method: str, **kwargs) -> dict:
        if not self._key:
            raise ProviderPaused(f"Secret {self._adapter.secret} fehlt")
        for attempt in range(self.retries + 1):
            if self.calls >= self.request_budget:
                raise BudgetExhausted("API-Request-Budget erreicht")
            self.calls += 1
            delay = 2 ** attempt
            try:
                # Never follow a provider-supplied URL with credentials; derive cursors only.
                response = self._session.request(method, self._adapter.endpoint, allow_redirects=False,
                                                 timeout=30, **kwargs)
            except (requests.Timeout, requests.ConnectionError):
                error = SearchError("Zeitüberschreitung oder Verbindungsfehler beim Suchanbieter")
            except requests.RequestException:
                raise SearchError("HTTP-Anfrage beim Suchanbieter fehlgeschlagen") from None
            else:
                status = response.status_code
                if status == 200:
                    try:
                        payload = response.json()
                    except ValueError:
                        raise SearchError("Suchanbieter lieferte ungültiges JSON") from None
                    if not isinstance(payload, dict):
                        raise SearchError("Ungültiges Antwortformat des Suchanbieters")
                    return payload
                if status in {401, 402, 403}:
                    raise ProviderPaused(f"Suchanbieter verweigert Zugriff (HTTP {status})")
                error = (ProviderPaused if status == 429 else SearchError)(f"Suchanbieter meldet HTTP {status}")
                if status not in {408, 429, 500, 502, 503, 504}:
                    raise error
                delay = http.retry_delay(response, attempt, 1)
            if delay > http.MAX_RETRY_AFTER_SECONDS:
                raise ProviderPaused(f"{error} (Retry-After überschreitet Wartebudget)")
            if attempt == self.retries or self.calls >= self.request_budget:
                raise error
            time.sleep(delay)
