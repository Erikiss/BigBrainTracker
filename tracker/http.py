"""HTTP conventions for the search adapters and publication verification."""

from __future__ import annotations

import datetime as dt
from email.utils import parsedate_to_datetime

import requests

USER_AGENT = "BigBrainTracker/1.0 (+https://github.com/Erikiss/BigBrainTracker)"

MAX_RETRY_AFTER_SECONDS = 120


def retry_delay(response: requests.Response, attempt: int, backoff: float) -> float:
    delay = backoff * (2 ** attempt)
    retry_after = response.headers.get("Retry-After", "").strip()
    if not retry_after:
        return delay
    try:
        return max(delay, float(retry_after))
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(retry_after)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=dt.timezone.utc)
            return max(delay, (retry_at - dt.datetime.now(dt.timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return delay
