"""Persistent paper identifiers shared by verification and report history."""

from __future__ import annotations

import re
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from .model import Publication

_ARXIV = re.compile(
    r"(?P<base>\d{4}\.\d{4,5}|[a-z][a-z.-]*/\d{7})(?:v\d+)?(?:\.pdf)?",
    re.IGNORECASE,
)
_ARXIV_HOSTS = {"arxiv.org", "www.arxiv.org", "export.arxiv.org"}
_DOI_HOSTS = {"doi.org", "www.doi.org", "dx.doi.org"}


def normalize_doi(value: str) -> str | None:
    value = value.strip()
    if value.lower().startswith(("http://", "https://")):
        try:
            url = urlsplit(value)
            if url.hostname not in _DOI_HOSTS:
                return None
            value = unquote(url.path.lstrip("/"))
        except ValueError:
            return None
    value = value.casefold().removeprefix("doi:").strip()
    return value if re.fullmatch(r"10\.\d{4,9}/[^\s]+", value) else None


def arxiv_id(value: str) -> str | None:
    """Return a versionless ID from an ID, arXiv DOI or publication URL."""
    value = value.strip().casefold()
    doi = normalize_doi(value)
    if doi:
        if not doi.startswith("10.48550/arxiv."):
            return None
        value = doi.removeprefix("10.48550/arxiv.")
    elif value.startswith(("http://", "https://")):
        try:
            url = urlsplit(value)
            if url.hostname not in _ARXIV_HOSTS:
                return None
            route = unquote(url.path).strip("/").split("/", 1)
        except ValueError:
            return None
        if len(route) != 2 or route[0] not in {"abs", "pdf", "html"}:
            return None
        value = route[1]
    match = _ARXIV.fullmatch(value.removeprefix("arxiv:").strip())
    return match["base"] if match else None


def canonical_url(value: str) -> str:
    """Prefer stable landing pages and remove only known tracking parameters."""
    try:
        parts = urlsplit(value.strip())
        if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None:
            return ""
        host = parts.hostname.lower().rstrip(".")
        port = parts.port
    except ValueError:
        return ""
    base_id = arxiv_id(value)
    if base_id:
        return "https://arxiv.org/abs/" + base_id
    doi = normalize_doi(value)
    if doi:
        return "https://doi.org/" + quote(doi, safe="/:()")
    if ":" in host:
        host = "[" + host + "]"
    if port is not None and (parts.scheme, port) not in {("http", 80), ("https", 443)}:
        host += f":{port}"
    query = []
    for param in parts.query.split("&"):
        key = unquote(param.partition("=")[0]).casefold()
        if not key.startswith("utm_") and key not in {"fbclid", "gclid"}:
            query.append(param)
    return urlunsplit((parts.scheme, host, parts.path or "/", "&".join(query), ""))


def identity_keys(publication: Publication) -> tuple[str, ...]:
    """Ordered arXiv, DOI and URL aliases. A title alone cannot identify a new work."""
    keys = []
    pid = publication.pid.removeprefix("url:")
    for value in (publication.arxiv_id or "", publication.doi or "", pid, publication.url):
        base_id = arxiv_id(value)
        if base_id:
            keys.append("arxiv:" + base_id)
    for value in (publication.doi or "", pid, publication.url):
        doi = normalize_doi(value)
        if doi:
            keys.append("doi:" + doi)
    for value in (publication.url, pid):
        url = canonical_url(value)
        if url:
            keys.append("url:" + url)
    if pid.startswith("openalex:"):
        keys.append(pid)
    return tuple(dict.fromkeys(keys))
