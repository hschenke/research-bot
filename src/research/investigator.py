"""Phase 2: Reiner Single-Pass-Investigator + globaler Deep-Research-Fact-Check über AI-Brain."""

from __future__ import annotations

import logging
from collections.abc import Callable

from src.config.domain_loader import load_default_domain_config, render_prompt_template
from src.domain.domain_config import DomainConfig
from src.domain.exceptions import JobCancelledError, ResearchBotError
from src.domain.models import (
    DepthProfile,
    ResearchJob,
    SourceCitation,
    SubTopicFinding,
    SubTopicPlan,
)
from src.research.brain_gateway import ResearchLLMGateway
from src.research.evidence_parser import extract_bullet_facts, extract_inline_citations

logger = logging.getLogger(__name__)

_MAX_SEARCH_QUERY_CHARS: int = 220


def build_focus_context(job: ResearchJob, cfg: DomainConfig) -> str:
    """Kombiniert Nutzer-Fokus und Formatvorgaben kompakt für die Recherche-Anweisung."""
    _fmt_key, fmt_preset = cfg.resolve_effective_format(
        job.topic,
        job.focus_instructions,
        job.report_format,
    )
    parts: list[str] = []
    if job.focus_instructions.strip():
        parts.append(f"Nutzer-Vorgaben: {job.focus_instructions.strip()}")
    if fmt_preset.omit_wrapper_sections:
        parts.append(f"Zielformat ({fmt_preset.label}): {fmt_preset.instructions}")
    return "\n".join(parts)


def build_clean_search_query(topic: str, subtopic: SubTopicPlan) -> str:
    """Erzeugt eine suchmaschinenoptimierte Anfrage ohne Prompt-Boilerplate für `ai_brain.ask`."""
    primary_queries = [q.strip() for q in subtopic.search_queries if q.strip()][:2]
    clean_topic = " ".join(topic.split())
    clean_title = " ".join(subtopic.title.split())
    if primary_queries:
        joined = " ".join(primary_queries)
        candidate = joined if clean_topic.lower() in joined.lower() else f"{clean_topic} {joined}"
    else:
        candidate = f"{clean_topic} {clean_title}"
    return " ".join(candidate.split())[:_MAX_SEARCH_QUERY_CHARS]


def investigate_subtopic(
    gateway: ResearchLLMGateway,
    job: ResearchJob,
    subtopic: SubTopicPlan,
    profile: DepthProfile,
    on_heartbeat: Callable[[], None] | None = None,
    domain_config: DomainConfig | None = None,
) -> SubTopicFinding:
    """Untersucht ein Teilthema in exakt einem Single-Pass-Aufruf über das zentrale AI-Brain."""
    cfg = domain_config or load_default_domain_config()
    lang_name = "Deutsch" if job.language == "de" else "US English"
    queries_str = ", ".join(subtopic.search_queries) or subtopic.title

    if profile.deep_detail_mode:
        sys_tpl = cfg.prompts.investigator_deep_system_prompt
        task_tpl = cfg.prompts.investigator_deep_user_prompt
    else:
        sys_tpl = cfg.prompts.investigator_system_prompt
        task_tpl = cfg.prompts.investigator_user_prompt

    sys_base = render_prompt_template(
        sys_tpl,
        {"language": lang_name, "style_rules": cfg.style.global_style_rules},
    )
    task_brief = render_prompt_template(
        task_tpl,
        {
            "topic": job.topic,
            "focus_block": build_focus_context(job, cfg),
            "subtopic_index": subtopic.index,
            "subtopic_title": subtopic.title,
            "guiding_question": subtopic.guiding_question,
            "search_queries": queries_str,
            "max_subtopic_bullets": profile.max_subtopic_bullets,
        },
    )
    # Suchanfrage bleibt sauber für AI-Brain-Search-Tools; volle Instruktion geht in `system_instruction`.
    search_query = build_clean_search_query(job.topic, subtopic)
    full_system_instruction = f"{sys_base}\n\n{task_brief}"

    grounded = gateway.generate_grounded(
        prompt=search_query,
        system_instruction=full_system_instruction,
    )
    if on_heartbeat:
        on_heartbeat()
    return SubTopicFinding(
        subtopic_index=subtopic.index,
        title=subtopic.title,
        analysis_markdown=grounded.text.strip(),
        key_facts=extract_bullet_facts(
            grounded.text, subtopic.title, max_facts=profile.max_subtopic_bullets
        ),
        citations=extract_inline_citations(grounded),
    )


def run_deep_verification(
    gateway: ResearchLLMGateway,
    job: ResearchJob,
    findings: list[SubTopicFinding],
    domain_config: DomainConfig,
    on_heartbeat: Callable[[], None] | None = None,
) -> tuple[str, list[SourceCitation]]:
    """Führt für Deep Research genau einen globalen Fact- & Gegenprüfungs-Pass aus."""
    if not findings:
        return "", []
    lang_name = "Deutsch" if job.language == "de" else "US English"
    summary_lines: list[str] = []
    for f in sorted(findings, key=lambda item: item.subtopic_index):
        facts_preview = "; ".join(f.key_facts[:3])
        summary_lines.append(f"- {f.title}: {facts_preview[:260]}")

    sys_base = render_prompt_template(
        domain_config.prompts.deep_verification_system_prompt,
        {"language": lang_name, "style_rules": domain_config.style.global_style_rules},
    )
    task_brief = render_prompt_template(
        domain_config.prompts.deep_verification_user_prompt,
        {
            "topic": job.topic,
            "focus_block": build_focus_context(job, domain_config),
            "findings_summary": "\n".join(summary_lines)[:2400],
        },
    )
    suffix = (
        "Kritik Risiken Vergleich Kennzahlen Gegenpositionen"
        if job.language == "de"
        else "criticism risks benchmarks limitations counterarguments"
    )
    search_query = " ".join(f"{job.topic} {suffix}".split())[:_MAX_SEARCH_QUERY_CHARS]

    try:
        grounded = gateway.generate_grounded(
            prompt=search_query,
            system_instruction=f"{sys_base}\n\n{task_brief}",
        )
    except JobCancelledError:
        raise
    except ResearchBotError as exc:
        logger.warning("Globaler Deep-Fact-Check übersprungen (%s).", exc)
        return "", []

    if on_heartbeat:
        on_heartbeat()
    return grounded.text.strip(), extract_inline_citations(grounded)
