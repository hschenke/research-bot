"""Phase 2.5 (Gesunder Mittelweg): Entity-Fokus-Audit, parallele Detail-Suche & 1-Call-Faktenextraktion."""

from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlparse

from pydantic import BaseModel, Field

from src.config.domain_loader import render_prompt_template
from src.domain.domain_config import DomainConfig
from src.domain.exceptions import JobCancelledError, ResearchBotError
from src.domain.models import DepthProfile, ResearchJob, SourceCitation, SubTopicFinding
from src.research.brain_gateway import ResearchLLMGateway, filter_supported_kwargs
from src.research.evidence_parser import extract_inline_citations, merge_citations
from src.research.investigator import build_focus_context, has_local_place_intent

logger = logging.getLogger(__name__)

_MAX_ENRICHMENT_QUERY_CHARS: int = 120
_UNSCRAPEABLE_HOST_MARKERS: tuple[str, ...] = (
    "google.com",
    "google.de",
    "maps.app.goo.gl",
    "vertexaisearch.cloud.google.com",
    "facebook.com",
    "instagram.com",
    "tiktok.com",
    "youtube.com",
    "youtu.be",
    "x.com",
    "twitter.com",
)
_SEARCH_LISTING_MARKERS: tuple[str, ...] = ("/search?", "find_desc=", "find_loc=", "/s?k=")
_PREFERRED_DETAIL_MARKERS: tuple[str, ...] = (
    "restaurantguru",
    "speisekarte",
    "speisekartenweb",
    "coolibri.",
    "11880.",
    "tripadvisor",
    "golocal",
    "lieferando",
    "opentable",
    "booking.com",
    "holidaycheck",
    "trustpilot",
    "yelp.",
    "foursquare",
    "thefork",
)


class _GapAuditPlan(BaseModel):
    """Ergebnis der globalen Fakten-Lückenprüfung über alle Teilbefunde hinweg."""

    missing_details_summary: str = Field(
        default="",
        description="Knappe Beschreibung fehlender Detaildaten (Bewertungen, Preise, Adressen, Links, Kennzahlen).",
    )
    enrichment_queries: list[str] = Field(
        default_factory=list,
        description="Präzise Einzel-Suchanfragen (EXAKT 1 konkreter Name/Eintrag pro Query, 4–7 Wörter).",
    )


def _build_findings_audit_digest(findings: list[SubTopicFinding]) -> str:
    blocks: list[str] = []
    for f in sorted(findings, key=lambda item: item.subtopic_index):
        blocks.append(f"### {f.subtopic_index}. {f.title}\n{f.analysis_markdown[:1100]}")
    return "\n\n".join(blocks)[:6800]


def _is_scrapeable_detail_url(url: str) -> bool:
    """Filtert unscrapeable JS-/Maps-Shells und generische Such-Übersichtsseiten heraus."""
    low = url.lower()
    if not (low.startswith("http://") or low.startswith("https://")):
        return False
    host = (urlparse(low).netloc or "").lower()
    if any(marker in host for marker in _UNSCRAPEABLE_HOST_MARKERS):
        return False
    return not any(marker in low for marker in _SEARCH_LISTING_MARKERS)


def _score_detail_url(cite: SourceCitation) -> tuple[int, int]:
    low = cite.url.lower()
    is_detail_portal = 1 if any(m in low for m in _PREFERRED_DETAIL_MARKERS) else 0
    has_rich_snippet = 1 if len(cite.snippet) >= 40 else 0
    return (is_detail_portal, has_rich_snippet)


def _pick_detail_urls_for_fetch(
    search_results: list[tuple[str, list[SourceCitation]]],
    max_pages: int,
) -> list[str]:
    """Wählt pro Entitäts-Suche die aussagekräftigste scrapeable Detail-URL aus."""
    chosen: list[str] = []
    seen: set[str] = set()
    for _query, cites in search_results:
        candidates = [c for c in cites if c.url not in seen and _is_scrapeable_detail_url(c.url)]
        if not candidates:
            continue
        candidates.sort(key=_score_detail_url, reverse=True)
        best_url = candidates[0].url
        seen.add(best_url)
        chosen.append(best_url)
        if len(chosen) >= max_pages:
            break
    return chosen


def _run_gap_audit(
    gateway: ResearchLLMGateway,
    job: ResearchJob,
    findings: list[SubTopicFinding],
    profile: DepthProfile,
    cfg: DomainConfig,
    lang_name: str,
) -> _GapAuditPlan | None:
    """Identifiziert in 1 Call fehlende Detailfakten und erzeugt 1-Entität-pro-Query-Anfragen."""
    sys_prompt = render_prompt_template(
        cfg.prompts.gap_audit_system_prompt,
        {"language": lang_name, "style_rules": cfg.style.global_style_rules},
    )
    user_prompt = render_prompt_template(
        cfg.prompts.gap_audit_user_prompt,
        {
            "topic": job.topic,
            "focus_block": build_focus_context(job, cfg),
            "depth_label": profile.label,
            "findings_count": len(findings),
            "findings_digest": _build_findings_audit_digest(findings),
            "max_queries": profile.max_enrichment_queries,
        },
    )
    try:
        return gateway.generate_structured(
            prompt=user_prompt,
            system_instruction=sys_prompt,
            schema_cls=_GapAuditPlan,
            **filter_supported_kwargs(gateway.generate_structured, {"task": "plan"}),
        )
    except JobCancelledError:
        raise
    except ResearchBotError as exc:
        logger.warning("Globaler Fakten-Audit übersprungen (%s).", exc)
        return None


def _run_search_and_batch_extract(
    gateway: ResearchLLMGateway,
    job: ResearchJob,
    queries: list[str],
    missing_summary: str,
    profile: DepthProfile,
    cfg: DomainConfig,
    lang_name: str,
    on_heartbeat: Callable[[], None] | None,
    on_action: Callable[[str], None] | None,
) -> tuple[str, list[SourceCitation]]:
    """Führt N Einzel-Entitäts-Suchen (0 LLM-Calls) + selektives Page-Fetch + 1 Batch-Extraktion aus."""
    search_fn = getattr(gateway, "search_web", None)
    fetch_fn = getattr(gateway, "fetch_page_text", None)
    text_fn = getattr(gateway, "generate_text", None)
    if not (callable(search_fn) and callable(text_fn)):
        return "", []

    search_results: list[tuple[str, list[SourceCitation]]] = []
    all_citations: list[SourceCitation] = []
    topic_is_local = has_local_place_intent(job.topic, job.focus_instructions)

    search_pool = ThreadPoolExecutor(max_workers=min(5, len(queries)), thread_name_prefix="enrich-s")
    search_cancelled = False
    try:
        futs = {}
        for idx, q in enumerate(queries):
            q_prefer_maps = topic_is_local or has_local_place_intent(q)
            q_scope = "local" if q_prefer_maps else "general"
            search_kwargs = filter_supported_kwargs(
                search_fn,
                {"prefer_maps": q_prefer_maps, "task": "search", "source_scope": q_scope},
            )
            futs[search_pool.submit(search_fn, q, max_results=6, **search_kwargs)] = (idx, q)
        ordered_hits: list[tuple[int, str, list[SourceCitation]]] = []
        for fut in as_completed(futs):
            idx, q = futs[fut]
            try:
                cites = fut.result()
            except JobCancelledError:
                search_cancelled = True
                for other in futs:
                    other.cancel()
                search_pool.shutdown(wait=False, cancel_futures=True)
                raise
            except Exception as exc:
                logger.debug("Enrichment-Suche '%s' übersprungen: %s", q, exc)
                cites = []
            ordered_hits.append((idx, q, cites))
            if cites:
                all_citations = merge_citations(all_citations, cites)
        ordered_hits.sort(key=lambda item: item[0])
        search_results = [(q, cites) for _, q, cites in ordered_hits]
    finally:
        if not search_cancelled:
            search_pool.shutdown(wait=True)

    if on_heartbeat:
        on_heartbeat()
    if not all_citations:
        return "", []

    fetched_pages: list[tuple[str, str, str]] = []
    max_pages = 5 if profile.deep_detail_mode else 3
    urls_to_fetch = _pick_detail_urls_for_fetch(search_results, max_pages=max_pages)
    if callable(fetch_fn) and urls_to_fetch:
        if on_action:
            on_action(f"📄 Lade {len(urls_to_fetch)} Detailseiten für Bewertungen, Preise & Adressen...")
        fetch_pool = ThreadPoolExecutor(max_workers=min(4, len(urls_to_fetch)), thread_name_prefix="enrich-f")
        fetch_cancelled = False
        try:
            f_map = {fetch_pool.submit(fetch_fn, u, max_chars=2200): u for u in urls_to_fetch}
            for fut in as_completed(f_map):
                url = f_map[fut]
                try:
                    page = fut.result()
                except JobCancelledError:
                    fetch_cancelled = True
                    for other in f_map:
                        other.cancel()
                    fetch_pool.shutdown(wait=False, cancel_futures=True)
                    raise
                except Exception:
                    page = None
                if page is not None:
                    fetched_pages.append((page[0], url, page[1]))
        finally:
            if not fetch_cancelled:
                fetch_pool.shutdown(wait=True)

    if on_heartbeat:
        on_heartbeat()

    evidence_blocks: list[str] = []
    for q, cites in search_results:
        lines = [f"### Suche: {q}"]
        for c in cites[:6]:
            snip = f" — {c.snippet}" if c.snippet else ""
            lines.append(f"- [{c.title}]({c.url}){snip}")
        if len(lines) > 1:
            evidence_blocks.append("\n".join(lines))

    if fetched_pages:
        page_blocks = [f"### Detailseite: {title} ({url})\n{body}" for title, url, body in fetched_pages]
        evidence_blocks.append("## Extrahierte Detailseiten\n" + "\n\n".join(page_blocks))

    if on_action:
        on_action("🧠 Extrahiere verifizierte Bewertungen, Preise, Adressen & Links...")

    sys_prompt = render_prompt_template(
        cfg.prompts.enrichment_system_prompt,
        {"language": lang_name, "style_rules": cfg.style.global_style_rules},
    )
    user_brief = render_prompt_template(
        cfg.prompts.enrichment_user_prompt,
        {
            "topic": job.topic,
            "focus_block": build_focus_context(job, cfg),
            "missing_summary": missing_summary or "Fehlende Bewertungen, Preise, Adressen & direkte Links.",
            "enrichment_query": " | ".join(queries),
        },
    )
    full_prompt = f"{user_brief}\n\n## Abgerufene Such-Snippets & Detailseiten\n\n" + "\n\n".join(evidence_blocks)[:14000]
    try:
        extracted = text_fn(
            full_prompt,
            system_instruction=sys_prompt,
            **filter_supported_kwargs(text_fn, {"task": "investigate"}),
        )
    except JobCancelledError:
        raise
    except ResearchBotError as exc:
        logger.warning("Batch-Detail-Extraktion übersprungen (%s).", exc)
        return "", all_citations

    if on_heartbeat:
        on_heartbeat()
    return str(getattr(extracted, "text", "") or "").strip(), merge_citations(
        all_citations, extract_inline_citations(extracted)
    )


def _run_grounded_fallback(
    gateway: ResearchLLMGateway,
    job: ResearchJob,
    queries: list[str],
    missing_summary: str,
    cfg: DomainConfig,
    lang_name: str,
    on_heartbeat: Callable[[], None] | None,
) -> tuple[str, list[SourceCitation]]:
    """Fallback für minimale Gateway-Doubles ohne `search_web()`/`generate_text()`."""
    capped = queries[:3]
    prefer_maps = has_local_place_intent(job.topic, job.focus_instructions)
    sys_base = render_prompt_template(
        cfg.prompts.enrichment_system_prompt,
        {"language": lang_name, "style_rules": cfg.style.global_style_rules},
    )
    enriched_blocks: list[tuple[int, str]] = []
    all_citations: list[SourceCitation] = []

    def _one(q: str) -> tuple[str, list[SourceCitation]]:
        task_brief = render_prompt_template(
            cfg.prompts.enrichment_user_prompt,
            {
                "topic": job.topic,
                "focus_block": build_focus_context(job, cfg),
                "missing_summary": missing_summary or "Fehlende Detailfakten.",
                "enrichment_query": q,
            },
        )
        q_prefer_maps = prefer_maps or has_local_place_intent(q)
        q_scope = "local" if q_prefer_maps else "general"
        grounded = gateway.generate_grounded(
            prompt=q,
            system_instruction=f"{sys_base}\n\n{task_brief}",
            **filter_supported_kwargs(
                gateway.generate_grounded,
                {"prefer_maps": q_prefer_maps, "task": "investigate", "source_scope": q_scope},
            ),
        )
        if on_heartbeat:
            on_heartbeat()
        return grounded.text.strip(), extract_inline_citations(grounded)

    pool = ThreadPoolExecutor(max_workers=len(capped), thread_name_prefix="enrich")
    cancelled_early = False
    try:
        f_map = {pool.submit(_one, q): (idx, q) for idx, q in enumerate(capped, start=1)}
        for fut in as_completed(f_map):
            idx, q = f_map[fut]
            try:
                text, cites = fut.result()
            except JobCancelledError:
                cancelled_early = True
                for other in f_map:
                    other.cancel()
                pool.shutdown(wait=False, cancel_futures=True)
                raise
            except ResearchBotError as exc:
                logger.warning("Detail-Enrichment '%s' übersprungen (%s).", q, exc)
                continue
            if text:
                enriched_blocks.append((idx, f"#### Ergänzung {idx} ({q})\n{text}"))
            if cites:
                all_citations = merge_citations(all_citations, cites)
    finally:
        if not cancelled_early:
            pool.shutdown(wait=True)

    enriched_blocks.sort(key=lambda pair: pair[0])
    return "\n\n".join(block for _, block in enriched_blocks), all_citations


def run_global_fact_enrichment(
    gateway: ResearchLLMGateway,
    job: ResearchJob,
    findings: list[SubTopicFinding],
    profile: DepthProfile,
    domain_config: DomainConfig,
    on_heartbeat: Callable[[], None] | None = None,
    on_action: Callable[[str], None] | None = None,
) -> tuple[str, list[SourceCitation]]:
    """Prüft Befunde global auf fehlende Details und reichert bis zu N Einzel-Entitäten in 1 schnellen Welle an."""
    max_q = profile.max_enrichment_queries
    if max_q <= 0 or not findings:
        return "", []

    lang_name = "Deutsch" if job.language == "de" else "US English"
    if on_action:
        on_action("🔍 Prüfe Befunde auf fehlende Bewertungen, Preise, Adressen & Links...")

    audit = _run_gap_audit(gateway, job, findings, profile, domain_config, lang_name)
    if on_heartbeat:
        on_heartbeat()
    if audit is None:
        return "", []

    queries: list[str] = []
    seen_q: set[str] = set()
    for raw_q in audit.enrichment_queries:
        cleaned = " ".join(str(raw_q or "").split())[:_MAX_ENRICHMENT_QUERY_CHARS]
        if cleaned and cleaned.lower() not in seen_q:
            seen_q.add(cleaned.lower())
            queries.append(cleaned)
        if len(queries) >= max_q:
            break

    if not queries:
        return "", []

    if on_action:
        on_action(f"🔎 Recherchiere Detaildaten für {len(queries)} konkrete Einträge parallel...")

    if callable(getattr(gateway, "search_web", None)) and callable(getattr(gateway, "generate_text", None)):
        return _run_search_and_batch_extract(
            gateway=gateway,
            job=job,
            queries=queries,
            missing_summary=audit.missing_details_summary,
            profile=profile,
            cfg=domain_config,
            lang_name=lang_name,
            on_heartbeat=on_heartbeat,
            on_action=on_action,
        )
    return _run_grounded_fallback(
        gateway=gateway,
        job=job,
        queries=queries,
        missing_summary=audit.missing_details_summary,
        cfg=domain_config,
        lang_name=lang_name,
        on_heartbeat=on_heartbeat,
    )
