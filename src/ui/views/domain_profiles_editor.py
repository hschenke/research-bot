"""Teil-Editor für Single-Pass Depth-Profile und App-/Context-Limits in der Web-App."""

from __future__ import annotations

import streamlit as st

from src.domain.domain_config import (
    DepthProfileConfig,
    DomainConfig,
    ProcessingLimitsConfig,
)
from src.domain.enums import ResearchDepth
from src.storage.base_repository import ResearchRepository
from src.ui.views.domain_prompts_editor import persist_config_update


def render_depth_profiles_tab(
    cfg: DomainConfig,
    repository: ResearchRepository,
    is_admin: bool,
) -> None:
    """Rendert die 2 Single-Pass Depth-Profile (`Free` & `Paid`) vollständig editierbar."""
    with st.form("form_depth_profiles", clear_on_submit=False):
        updated_depths: dict[ResearchDepth, DepthProfileConfig] = {}
        for depth in ResearchDepth:
            prof = cfg.depth_profiles.get(depth) or next(iter(cfg.depth_profiles.values()))
            with st.expander(f"{prof.label} (`{depth.value}`)", expanded=False):
                updated_depths[depth] = _render_single_depth_inputs(depth, prof, is_admin)

        saved = st.form_submit_button(
            "💾 Depth Profiles speichern",
            type="primary",
            width="stretch",
            disabled=not is_admin,
        )

    if saved and is_admin:
        persist_config_update(repository, cfg.model_copy(update={"depth_profiles": updated_depths}))


def _render_single_depth_inputs(
    depth: ResearchDepth,
    prof: DepthProfileConfig,
    is_admin: bool,
) -> DepthProfileConfig:
    k = depth.value
    r1c1, r1c2 = st.columns(2)
    with r1c1:
        lbl = st.text_input("Label", value=prof.label, disabled=not is_admin, key=f"dcfg_dp_lbl_{k}")
    with r1c2:
        words = st.text_input("Target Words", value=prof.target_word_range, disabled=not is_admin, key=f"dcfg_dp_w_{k}")

    r2c1, r2c2, r2c3, r2c4 = st.columns(4)
    with r2c1:
        sub_cnt = st.number_input("Max. Subtopics", 1, 20, prof.subtopic_count, disabled=not is_admin, key=f"dcfg_dp_sc_{k}")
    with r2c2:
        bullets = st.number_input("Bullets/Subtopic", 1, 15, prof.max_subtopic_bullets, disabled=not is_admin, key=f"dcfg_dp_bl_{k}")
    with r2c3:
        par = st.number_input("Parallel Workers", 1, 6, prof.parallel_subtopics, disabled=not is_admin, key=f"dcfg_dp_p_{k}")
    with r2c4:
        enrich_q = st.number_input(
            "Fact-Enrichment",
            0,
            10,
            prof.max_enrichment_queries,
            disabled=not is_admin,
            key=f"dcfg_dp_eq_{k}",
            help="Parallele Einzel-Entitäts-Abfragen für fehlende Bewertungen, Preise, Adressen & Links (0 = reiner Single-Pass).",
        )

    r3c1, r3c2 = st.columns(2)
    with r3c1:
        deep_base = st.checkbox(
            "🔬 Deep Baseline",
            value=prof.enable_deep_baseline,
            disabled=not is_admin,
            key=f"dcfg_dp_db_{k}",
            help="1 kompakte Voranalyse vor den Teilthemen für breiteren Überblick",
        )
    with r3c2:
        deep_detail = st.checkbox(
            "🧠 Deep Detail-Prompt",
            value=prof.deep_detail_mode,
            disabled=not is_admin,
            key=f"dcfg_dp_dd_{k}",
            help="Nutzt den erweiterten Analyse-Prompt (Benchmarks, Risiken, Primärquellen)",
        )

    return DepthProfileConfig(
        label=lbl,
        subtopic_count=int(sub_cnt),
        target_word_range=words,
        max_subtopic_bullets=int(bullets),
        parallel_subtopics=int(par),
        max_enrichment_queries=int(enrich_q),
        enable_deep_baseline=deep_base,
        deep_detail_mode=deep_detail,
    )


def render_app_and_limits_tab(
    cfg: DomainConfig,
    repository: ResearchRepository,
    is_admin: bool,
) -> None:
    """Rendert Anwendungs-Defaults sowie Context- und Worker-Limits."""
    fmt_keys = list(cfg.report_formats.keys())
    depth_opts = list(ResearchDepth)
    lim = cfg.limits

    with st.form("form_app_and_limits", clear_on_submit=False):
        with st.expander("🎯 Defaults (Language, Modus, Format)", expanded=False):
            c1, c2, c3 = st.columns(3)
            with c1:
                def_lang = st.selectbox(
                    "Default Language",
                    options=["de", "en"],
                    index=0 if cfg.default_language == "de" else 1,
                    format_func=lambda code: "Deutsch" if code == "de" else "English",
                    disabled=not is_admin,
                )
            with c2:
                def_depth = st.selectbox(
                    "Default Modus",
                    options=depth_opts,
                    index=depth_opts.index(cfg.default_depth) if cfg.default_depth in depth_opts else 0,
                    format_func=lambda d: cfg.get_depth_profile(d).label,
                    disabled=not is_admin,
                )
            with c3:
                def_fmt = st.selectbox(
                    "Default Format",
                    options=fmt_keys,
                    index=fmt_keys.index(cfg.default_report_format) if cfg.default_report_format in fmt_keys else 0,
                    format_func=lambda k: cfg.report_formats[k].label,
                    disabled=not is_admin,
                )

        with st.expander("⚙️ Context & Worker Limits", expanded=False):
            l1, l2, l3 = st.columns(3)
            with l1:
                max_sq = st.number_input("Queries/Subtopic", 1, 6, lim.max_search_queries_per_subtopic, disabled=not is_admin)
                max_tk = st.number_input("Max. Takeaways", 1, 12, lim.max_takeaways_count, disabled=not is_admin)
            with l2:
                max_fc = st.number_input("Chars/Finding", 500, 12000, lim.max_finding_chars_in_synthesis, step=100, disabled=not is_admin)
                max_bc = st.number_input("Chars Baseline", 500, 12000, lim.max_baseline_chars_in_context, step=100, disabled=not is_admin)
            with l3:
                max_loc = st.number_input("Local Worker Jobs", 1, 16, cfg.max_concurrent_local_jobs, disabled=not is_admin)
                stale_m = st.number_input("Watchdog Timeout (m)", 1, 180, cfg.stale_job_timeout_minutes, disabled=not is_admin)

        saved = st.form_submit_button(
            "💾 Limits & Defaults speichern",
            type="primary",
            width="stretch",
            disabled=not is_admin,
        )

    if saved and is_admin:
        new_limits = ProcessingLimitsConfig(
            max_search_queries_per_subtopic=int(max_sq),
            max_finding_chars_in_synthesis=int(max_fc),
            max_baseline_chars_in_context=int(max_bc),
            max_takeaways_count=int(max_tk),
        )
        persist_config_update(
            repository,
            cfg.model_copy(
                update={
                    "default_language": def_lang,
                    "default_depth": def_depth,
                    "default_report_format": def_fmt,
                    "max_concurrent_local_jobs": int(max_loc),
                    "stale_job_timeout_minutes": int(stale_m),
                    "limits": new_limits,
                }
            ),
        )
