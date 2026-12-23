"""Small HTTP helper with retries and a shared session."""

from __future__ import annotations

import datetime as dt
from email.utils import parsedate_to_datetime
import re
import time

import requests

USER_AGENT = "BigBrainTracker/1.0 (+https://github.com/Erikiss/BigBrainTracker)"

_RETRY_STATUS = {429, 500, 502, 503, 504}
MAX_RETRY_AFTER_SECONDS = 120

_SECRET_PARAM_RE = re.compile(r"\b(mailto|api_key)=[^&\s'\")]+", re.IGNORECASE)

_session = requests.Session()
_session.headers["User-Agent"] = USER_AGENT


class HttpError(RuntimeError):
    """Request failed after all retries (or with a non-retryable status)."""


class SourcePausedError(HttpError):
    """Source denied access; pause it and resume on a later run.

    ``retry_after`` is the wait in seconds demanded by the server, or ``None``
    if it named none (the caller then applies the source's own default).
    """

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class RateLimitError(SourcePausedError):
    """The source is throttling us (not caused by the individual query)."""


def _redact(text: object) -> str:
    """Keep contact address and API key out of the (public) Actions log."""
    return _SECRET_PARAM_RE.sub(r"\1=***", str(text))


def _parse_retry_after(response: requests.Response) -> float | None:
    """Seconds from the Retry-After header (delta or HTTP date), else ``None``."""
    value = response.headers.get("Retry-After", "").strip()
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=dt.timezone.utc)
            seconds = (retry_at - dt.datetime.now(dt.timezone.utc)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return None
    if not 0 <= seconds < float("inf"):  # negativ, unendlich oder NaN
        return None
    return seconds


def _retry_delay(response: requests.Response, attempt: int, backoff: float) -> float:
    return max(backoff * (2 ** attempt), _parse_retry_after(response) or 0.0)


def get(url: str, params: dict | None = None, *,
        headers: dict[str, str] | None = None,
        timeout: float = 30.0, retries: int = 3, backoff: float = 2.0,
        max_retry_after: float = MAX_RETRY_AFTER_SECONDS) -> requests.Response:
    last_error = ""
    for attempt in range(retries + 1):
        response = None
        try:
            response = _session.get(url, params=params, headers=headers, timeout=timeout)
        except (requests.ConnectionError, requests.Timeout) as exc:
            last_error = _redact(exc)
        if response is not None:
            status = response.status_code
            last_error = f"HTTP {status} für {_redact(response.url)}"
            retry_after = _parse_retry_after(response)
            if status == 403:
                raise SourcePausedError(last_error, retry_after)
            if status not in _RETRY_STATUS:
                if status >= 400:
                    raise HttpError(last_error)  # nicht sinnvoll wiederholbar
                return response
            # Gilt auch für 503 & Co.: nie stundenlang im Runner schlafen.
            if retry_after is not None and retry_after > max_retry_after:
                raise RateLimitError(
                    f"HTTP {status} mit Retry-After {retry_after:.0f}s "
                    f"für {_redact(response.url)}",
                    retry_after,
                )
            if attempt == retries and status == 429:
                raise RateLimitError(last_error, retry_after)
        if attempt < retries:
            time.sleep(
                _retry_delay(response, attempt, backoff) if response is not None
                else backoff * (2 ** attempt)
            )
    raise HttpError(last_error)
