"""Phase 2: Präziser Single-Pass-Investigator mit sauberer Einzel-Suchanfrage & Geo-Erkennung."""

from __future__ import annotations

import re
from collections.abc import Callable

from src.config.domain_loader import load_default_domain_config, render_prompt_template
from src.domain.domain_config import DomainConfig
from src.domain.models import DepthProfile, ResearchJob, SubTopicFinding, SubTopicPlan
from src.research.brain_gateway import ResearchLLMGateway, filter_supported_kwargs
from src.research.evidence_parser import extract_bullet_facts, extract_inline_citations

_MAX_SEARCH_QUERY_CHARS: int = 135

_LOCAL_PLACE_RE = re.compile(
    r"\b(?:restaurant|restaurants|gaststätte|lokal|bistro|trattoria|pizzeria|tapas|bar|bars|"
    r"café|cafe|cafés|bäckerei|hotel|hotels|unterkunft|pension|hostel|ferienwohnung|"
    r"strand|strände|badesee|badeseen|ausflug|sehenswürdigkeit|museum|park|laden|shop|geschäft|"
    r"adresse|adressen|standort|anfahrt|öffnungszeiten|maps|google maps|stadtteil|altstadt|innenstadt|"
    r"near me|nearby|places|dining|eatery|bakery|beach|beaches)\b",
    re.IGNORECASE,
)

_ATTRIBUTE_HINTS: tuple[tuple[str, str], ...] = (
    ("adresse", "Adresse"),
    ("address", "address"),
    ("bewertung", "Bewertung"),
    ("sterne", "Bewertung"),
    ("rating", "rating"),
    ("durchschnittspreis", "Preise"),
    ("preis", "Preise"),
    ("price", "prices"),
    ("kosten", "Kosten"),
)


def has_local_place_intent(topic: str, focus_instructions: str = "") -> bool:
    """Erkennt Orts-, Gastro-, Hotel-, Adress- oder Ausflugsbezug für Geo-Smart Maps."""
    combined = f"{topic} {focus_instructions}"
    return bool(_LOCAL_PLACE_RE.search(combined))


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


def build_clean_search_query(
    topic: str,
    subtopic: SubTopicPlan,
    focus_instructions: str = "",
) -> str:
    """Erzeugt EINE kurze, präzise Web-Suchanfrage ohne doppelte Query-Verknüpfung oder Boilerplate."""
    clean_topic = " ".join(topic.split())
    clean_title = " ".join(subtopic.title.split())
    first_query = next((q.strip() for q in subtopic.search_queries if q.strip()), "")

    if first_query:
        # Nutze die beste Einzel-Query; ergänze das Thema nur, wenn es noch nicht vorkommt
        topic_tokens = [t.lower() for t in clean_topic.split() if len(t) >= 4]
        has_topic_overlap = any(tok in first_query.lower() for tok in topic_tokens[:3])
        base = first_query if has_topic_overlap else f"{clean_topic} {first_query}"
    else:
        base = f"{clean_topic} {clean_title}"

    # Ergänze bis zu 2 explizit im Fokus verlangte Kernattribute (z. B. Bewertung, Preise, Adresse)
    if focus_instructions.strip():
        focus_low = focus_instructions.lower()
        base_low = base.lower()
        added: list[str] = []
        for trigger, hint in _ATTRIBUTE_HINTS:
            if trigger in focus_low and hint.lower() not in base_low and hint not in added:
                added.append(hint)
                if len(added) >= 2:
                    break
        if added:
            base = f"{base} {' '.join(added)}"

    return " ".join(base.split())[:_MAX_SEARCH_QUERY_CHARS]


def investigate_subtopic(
    gateway: ResearchLLMGateway,
    job: ResearchJob,
    subtopic: SubTopicPlan,
    profile: DepthProfile,
    on_heartbeat: Callable[[], None] | None = None,
    domain_config: DomainConfig | None = None,
) -> SubTopicFinding:
    """Untersucht ein Teilthema im schnellen Single-Pass über das zentrale AI-Brain."""
    cfg = domain_config or load_default_domain_config()
    lang_name = "Deutsch" if job.language == "de" else "US English"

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
            "max_subtopic_bullets": profile.max_subtopic_bullets,
        },
    )
    search_query = build_clean_search_query(job.topic, subtopic, job.focus_instructions)
    prefer_maps = has_local_place_intent(job.topic, job.focus_instructions)
    source_scope = "local" if prefer_maps else subtopic.source_scope

    grounded = gateway.generate_grounded(
        prompt=search_query,
        system_instruction=f"{sys_base}\n\n{task_brief}",
        **filter_supported_kwargs(
            gateway.generate_grounded,
            {
                "prefer_maps": prefer_maps,
                "task": "investigate",
                "source_scope": source_scope,
            },
        ),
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
