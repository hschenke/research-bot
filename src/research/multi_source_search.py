"""Multi-Source Recherche-Aggregator (AI-Brain primär + kostenfreier lokaler Multi-Source-Fallback)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from src.config.settings import AppSettings
from src.domain.domain_config import ModelRoutingConfig
from src.domain.models import SourceCitation
from src.research.arxiv_search import search_arxiv
from src.research.brain_client import (
    borrow_ai_brain,
    convert_brain_citations,
    is_ai_brain_configured,
    resolve_brain_call_options,
)
from src.research.hackernews_search import search_hackernews
from src.research.reddit_search import search_reddit_community
from src.research.web_search_fallback import _search_duckduckgo_html, _search_wikipedia_api

logger = logging.getLogger(__name__)


def _search_via_ai_brain(
    cleaned_query: str,
    *,
    language: str,
    max_results: int,
    brain: Any | None,
    tier_override: str | None,
    on_action: Callable[[str], None] | None,
) -> list[SourceCitation]:
    """Fragt primär `brain.search(...)` gemäß AppBrainPolicy/Job-Override ab."""
    with borrow_ai_brain(brain) as active_brain:
        eff_search_tier, eff_paid, eff_maps = resolve_brain_call_options(active_brain, tier_override)
        search_kwargs: dict[str, Any] = {
            "tier": eff_search_tier,
            "language": language,
            "max_results": max_results,
            "allow_paid": eff_paid,
        }
        if eff_maps is not None:
            search_kwargs["use_maps"] = eff_maps
        if on_action is not None:
            search_kwargs["on_action"] = on_action
        result = active_brain.search(cleaned_query, **search_kwargs)
        return convert_brain_citations(getattr(result, "citations", ()))[:max_results]


def search_multi_source_tools(
    query: str,
    language: str = "de",
    routing: ModelRoutingConfig | None = None,
    max_results: int = 8,
    settings: AppSettings | None = None,
    *,
    brain: Any | None = None,
    tier_override: str | None = None,
    on_action: Callable[[str], None] | None = None,
) -> list[SourceCitation]:
    """Kombiniert primär `ai_brain.search` (falls aktiv) mit lokalem Multi-Source-Fallback."""
    cleaned_query = " ".join(query.split())[:180]
    if not cleaned_query:
        return []

    if brain is not None or is_ai_brain_configured():
        try:
            brain_hits = _search_via_ai_brain(
                cleaned_query,
                language=language,
                max_results=max_results,
                brain=brain,
                tier_override=tier_override,
                on_action=on_action,
            )
            if brain_hits:
                return brain_hits
        except Exception as exc:
            logger.warning(
                "AI-Brain Suche fehlgeschlagen (%s) – Fallback auf lokale Such-Tools.",
                exc,
            )

    enable_ddg = routing.enable_duckduckgo_search if routing else True
    enable_reddit = routing.enable_reddit_search if routing else True
    enable_hn = routing.enable_hackernews_search if routing else True
    enable_wiki = routing.enable_wikipedia_search if routing else True
    enable_arxiv = routing.enable_arxiv_search if routing else False

    collected: list[SourceCitation] = []
    seen_urls: set[str] = set()

    def _append_many(items: list[SourceCitation], limit: int) -> None:
        added = 0
        for item in items:
            if item.url not in seen_urls:
                seen_urls.add(item.url)
                collected.append(item)
                added += 1
                if added >= limit:
                    break

    # 1. DuckDuckGo (Allgemeine Websuche)
    if enable_ddg:
        _append_many(_search_duckduckgo_html(cleaned_query, max_results=3), 3)

    # 2. Reddit Community-Suche
    if enable_reddit:
        client_id = settings.reddit_client_id if settings else ""
        client_sec = settings.reddit_client_secret if settings else ""
        _append_many(
            search_reddit_community(
                cleaned_query,
                max_results=3,
                client_id=client_id,
                client_secret=client_sec,
            ),
            2,
        )

    # 3. Hacker News Tech & Startup Suche
    if enable_hn:
        _append_many(search_hackernews(cleaned_query, max_results=3), 2)

    # 4. Wikipedia Enzyklopädie
    if enable_wiki:
        _append_many(_search_wikipedia_api(cleaned_query, language=language, max_results=2), 2)

    # 5. ArXiv wissenschaftliche Preprints
    if enable_arxiv:
        _append_many(search_arxiv(cleaned_query, max_results=2), 2)

    return collected[:max_results]
