"""Phase 2.5 (Gesunder Mittelweg): Globaler Fakten-Audit & paralleles Detail-Enrichment."""

from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed

from pydantic import BaseModel, Field

from src.config.domain_loader import render_prompt_template
from src.domain.domain_config import DomainConfig
from src.domain.exceptions import JobCancelledError, ResearchBotError
from src.domain.models import DepthProfile, ResearchJob, SourceCitation, SubTopicFinding
from src.research.brain_gateway import ResearchLLMGateway
from src.research.evidence_parser import extract_inline_citations, merge_citations
from src.research.investigator import build_focus_context, has_local_place_intent

logger = logging.getLogger(__name__)

_MAX_ENRICHMENT_QUERY_CHARS: int = 140


class _GapAuditPlan(BaseModel):
    """Ergebnis der globalen Fakten-Lückenprüfung über alle Teilbefunde hinweg."""

    missing_details_summary: str = Field(
        default="",
        description="Knappe Beschreibung fehlender konkreter Detaildaten (z. B. Bewertungen, Preise, Adressen, Kennzahlen).",
    )
    enrichment_queries: list[str] = Field(
        default_factory=list,
        description="Kurze, präzise Web-Suchanfragen (je 4–8 Wörter) für die fehlenden Detailfakten.",
    )


def _build_findings_audit_digest(findings: list[SubTopicFinding]) -> str:
    blocks: list[str] = []
    for f in sorted(findings, key=lambda item: item.subtopic_index):
        blocks.append(f"### {f.subtopic_index}. {f.title}\n{f.analysis_markdown[:950]}")
    return "\n\n".join(blocks)[:6000]


def _run_gap_audit(
    gateway: ResearchLLMGateway,
    job: ResearchJob,
    findings: list[SubTopicFinding],
    profile: DepthProfile,
    cfg: DomainConfig,
    lang_name: str,
) -> _GapAuditPlan | None:
    """Identifiziert in 1 kompakten Call fehlende Detailfakten und formuliert gezielte Suchanfragen."""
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
        )
    except JobCancelledError:
        raise
    except ResearchBotError as exc:
        logger.warning("Globaler Fakten-Audit übersprungen (%s).", exc)
        return None


def _execute_single_enrichment_query(
    gateway: ResearchLLMGateway,
    job: ResearchJob,
    query: str,
    missing_summary: str,
    cfg: DomainConfig,
    lang_name: str,
    prefer_maps: bool,
    on_heartbeat: Callable[[], None] | None,
) -> tuple[str, list[SourceCitation]]:
    clean_q = " ".join(query.split())[:_MAX_ENRICHMENT_QUERY_CHARS]
    sys_base = render_prompt_template(
        cfg.prompts.enrichment_system_prompt,
        {"language": lang_name, "style_rules": cfg.style.global_style_rules},
    )
    task_brief = render_prompt_template(
        cfg.prompts.enrichment_user_prompt,
        {
            "topic": job.topic,
            "focus_block": build_focus_context(job, cfg),
            "missing_summary": missing_summary or "Fehlende konkrete Detaildaten & Gegenprüfung.",
            "enrichment_query": clean_q,
        },
    )
    try:
        grounded = gateway.generate_grounded(
            prompt=clean_q,
            system_instruction=f"{sys_base}\n\n{task_brief}",
            prefer_maps=prefer_maps,
        )
    except TypeError:
        grounded = gateway.generate_grounded(
            prompt=clean_q,
            system_instruction=f"{sys_base}\n\n{task_brief}",
        )
    if on_heartbeat:
        on_heartbeat()
    return grounded.text.strip(), extract_inline_citations(grounded)


def run_global_fact_enrichment(
    gateway: ResearchLLMGateway,
    job: ResearchJob,
    findings: list[SubTopicFinding],
    profile: DepthProfile,
    domain_config: DomainConfig,
    on_heartbeat: Callable[[], None] | None = None,
    on_action: Callable[[str], None] | None = None,
) -> tuple[str, list[SourceCitation]]:
    """Prüft alle Befunde global auf fehlende Details (Bewertung, Preise, Adresse, Kennzahlen)
    und reichert diese in einer einzigen parallelen Welle (max. 2–3 Calls) an."""
    max_q = profile.max_enrichment_queries
    if max_q <= 0 or not findings:
        return "", []

    lang_name = "Deutsch" if job.language == "de" else "US English"
    if on_action:
        on_action("🔍 Prüfe Befunde auf fehlende Detaildaten (Bewertungen, Preise, Adressen, Kennzahlen)...")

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

    prefer_maps = has_local_place_intent(job.topic, job.focus_instructions)
    if on_action:
        on_action(f"🔎 Ergänze fehlende Detaildaten ({len(queries)} gezielte Abfrage(n) parallel)...")

    enriched_blocks: list[tuple[int, str]] = []
    all_citations: list[SourceCitation] = []

    with ThreadPoolExecutor(max_workers=len(queries), thread_name_prefix="enrich") as pool:
        future_map = {
            pool.submit(
                _execute_single_enrichment_query,
                gateway,
                job,
                q,
                audit.missing_details_summary,
                domain_config,
                lang_name,
                prefer_maps or has_local_place_intent(q),
                on_heartbeat,
            ): (idx, q)
            for idx, q in enumerate(queries, start=1)
        }
        for fut in as_completed(future_map):
            idx, q = future_map[fut]
            try:
                text, cites = fut.result()
            except JobCancelledError:
                for other in future_map:
                    other.cancel()
                raise
            except ResearchBotError as exc:
                logger.warning("Detail-Enrichment '%s' übersprungen (%s).", q, exc)
                continue
            if text:
                enriched_blocks.append((idx, f"#### Ergänzung {idx} ({q})\n{text}"))
            if cites:
                all_citations = merge_citations(all_citations, cites)

    enriched_blocks.sort(key=lambda pair: pair[0])
    combined_md = "\n\n".join(block for _, block in enriched_blocks)
    return combined_md, all_citations
