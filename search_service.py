"""Aethery web search with Tavily primary and DuckDuckGo fallback.

The module deliberately returns a small, stable result schema consumed by
chat_service.py: {"sources": [{title, url, domain, content}, ...]}.
"""
from __future__ import annotations

import json
import logging
import threading
import urllib.request
from itertools import cycle
from urllib.parse import urlparse

from config import (
    SEARCH_PROVIDER_ORDER,
    SEARCH_TIMEOUT_SECONDS,
    TAVILY_API_KEYS,
    WEB_SEARCH_ENABLED,
    WEB_SEARCH_MAX_RESULTS,
    WEB_SEARCH_MAX_SOURCES,
)

logger = logging.getLogger(__name__)
_key_lock = threading.Lock()
_key_cycle = cycle(TAVILY_API_KEYS) if TAVILY_API_KEYS else None


def _next_tavily_key():
    if not _key_cycle:
        return None

    with _key_lock:
        return next(_key_cycle)


def _normalise_source(item):
    if not isinstance(item, dict):
        return None

    url = str(
        item.get("url") or item.get("href") or ""
    ).strip()

    if not url.startswith(("https://", "http://")):
        return None

    title = str(
        item.get("title") or "Untitled source"
    ).strip()[:300]

    content = str(
        item.get("raw_content")
        or item.get("content")
        or item.get("body")
        or ""
    ).strip()

    if not content:
        return None

    domain = urlparse(url).netloc.lower()

    return {
        "title": title,
        "url": url,
        "domain": domain,
        "content": content[:6000],
    }


def _tavily_search(query: str, depth: str):
    key = _next_tavily_key()

    if not key:
        return []

    payload = {
        "api_key": key,
        "query": query,
        "search_depth": (
            "advanced" if depth == "advanced" else "basic"
        ),
        "max_results": WEB_SEARCH_MAX_RESULTS,
        "include_answer": False,
        "include_raw_content": True,
    }

    request = urllib.request.Request(
        "https://api.tavily.com/search",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )

    with urllib.request.urlopen(
        request,
        timeout=SEARCH_TIMEOUT_SECONDS
    ) as response:
        data = json.loads(
            response.read().decode("utf-8")
        )

    return [
        source
        for item in data.get("results", [])
        if (source := _normalise_source(item))
    ]


def _duckduckgo_search(query: str):
    try:
        from ddgs import DDGS

    except ImportError as error:
        raise RuntimeError(
            "DuckDuckGo search package is not installed. "
            "Run pip install ddgs."
        ) from error

    try:
        with DDGS(timeout=SEARCH_TIMEOUT_SECONDS) as client:
            results = client.text(
                query,
                max_results=WEB_SEARCH_MAX_RESULTS
            )

    except TypeError:
        # Compatibility with DDGS releases that don't accept timeout.
        with DDGS() as client:
            results = client.text(
                query,
                max_results=WEB_SEARCH_MAX_RESULTS
            )

    return [
        source
        for item in (results or [])
        if (source := _normalise_source(item))
    ]


def search_many(queries, depth="basic"):
    """Search multiple short queries, deduplicate URLs, and return sources."""

    if not WEB_SEARCH_ENABLED:
        return {
            "sources": [],
            "queries": [],
            "error": "Web search is disabled.",
        }

    if isinstance(queries, str):
        queries = [queries]

    if not isinstance(queries, (list, tuple)):
        raise ValueError(
            "Search queries must be a list of text values."
        )

    cleaned = []

    for query in queries[:5]:
        if isinstance(query, str):
            query = " ".join(query.split())[:400]

            if query and query not in cleaned:
                cleaned.append(query)

    if not cleaned:
        return {
            "sources": [],
            "queries": [],
            "error": "No valid search query was supplied.",
        }

    sources = []
    seen = set()

    providers = [
        name
        for name in SEARCH_PROVIDER_ORDER
        if name in {"tavily", "duckduckgo"}
    ]

    if not providers:
        providers = ["tavily", "duckduckgo"]

    for query in cleaned:
        found = []

        for provider in providers:
            try:
                if provider == "tavily" and TAVILY_API_KEYS:
                    found = _tavily_search(query, depth)

                elif provider == "duckduckgo":
                    found = _duckduckgo_search(query)

                else:
                    continue

                if found:
                    break

            except Exception as error:
                logger.warning(
                    "Search provider %s failed (%s).",
                    provider,
                    type(error).__name__,
                )

        for source in found:
            url = source["url"].rstrip("/")

            if url not in seen:
                seen.add(url)
                sources.append(source)

            if len(sources) >= WEB_SEARCH_MAX_SOURCES:
                break

        if len(sources) >= WEB_SEARCH_MAX_SOURCES:
            break

    return {
        "sources": sources[:WEB_SEARCH_MAX_SOURCES],
        "queries": cleaned,
    }


def search_status():
    configured = bool(
        WEB_SEARCH_ENABLED
        and (TAVILY_API_KEYS or _ddgs_available())
    )

    return {
        "enabled": bool(WEB_SEARCH_ENABLED),
        "configured": configured,
        "providers": {
            "tavily": {
                "configured": bool(TAVILY_API_KEYS),
                "keys": len(TAVILY_API_KEYS),
            },
            "duckduckgo": {
                "configured": _ddgs_available(),
            },
        },
    }


def _ddgs_available():
    try:
        import ddgs  # noqa: F401
        return True

    except ImportError:
        return False