"""Tab 1: Formular zum Starten neuer Web-Recherchen über das zentrale AI-Brain."""

from __future__ import annotations

import streamlit as st

from src.config.domain_loader import load_default_domain_config
from src.config.settings import AppSettings
from src.domain.domain_config import DomainConfig
from src.domain.enums import AuthRole, ResearchDepth, WorkerMode
from src.domain.exceptions import DispatchError, InputValidationError, ResearchBotError
from src.research.brain_client import build_stale_ai_brain_warning, is_ai_brain_configured
from src.security.sanitization import validate_research_request
from src.storage.base_repository import ResearchRepository
from src.ui.launch_overlay import run_with_page_lock
from src.worker.dispatcher import JobDispatcher, resolve_effective_worker_mode


def render_new_research_view(
    settings: AppSettings,
    repository: ResearchRepository,
    role: AuthRole,
    domain_config: DomainConfig | None = None,
) -> None:
    """Rendert das schlanke Eingabeformular mit Format-, Modus- (1:1 AI-Brain-Tier) und Sprachauswahl."""
    cfg = domain_config or repository.get_domain_config() or load_default_domain_config()

    if role != AuthRole.ADMIN:
        st.info("🔒 **Read-Only** – Bitte in der Sidebar als Admin einloggen.")
        return

    brain_ready = is_ai_brain_configured()
    if not brain_ready:
        st.warning("⚠️ Kein `AI_BRAIN_KEY` in `.env` oder `st.secrets` konfiguriert.")
    elif (
        stale_notice := build_stale_ai_brain_warning(
            github_worker_active=resolve_effective_worker_mode(settings) == WorkerMode.GITHUB,
        )
    ):
        st.warning(stale_notice)

    depth_options = list(ResearchDepth)
    default_depth_idx = (
        depth_options.index(cfg.default_depth) if cfg.default_depth in depth_options else 0
    )
    format_keys = list(cfg.report_formats.keys())
    default_fmt_idx = (
        format_keys.index(cfg.default_report_format)
        if cfg.default_report_format in format_keys
        else 0
    )

    with (
        st.container(key="rb_launch_form_research"),
        st.form("create_research_job_form", clear_on_submit=False),
    ):
        topic = st.text_input(
            "🔎 Recherche-Thema *",
            placeholder="z. B. Top 7 Badeseen in Bayern – kurze Liste",
            max_chars=300,
        )
        focus_instructions = st.text_area(
            "🎯 Fokus & Constraints (optional)",
            placeholder="z. B. Fokus auf Bewertungen, Durchschnittspreise & Adresse, kein Fließtext...",
            height=80,
            max_chars=2000,
        )

        col_fmt, col_depth, col_lang = st.columns([1.3, 1.3, 0.9])
        with col_fmt:
            selected_format = st.selectbox(
                "📐 Format",
                options=format_keys,
                index=default_fmt_idx,
                format_func=lambda k: cfg.report_formats[k].label,
            )
        with col_depth:
            selected_depth = st.selectbox(
                "⚡ Modus",
                options=depth_options,
                index=default_depth_idx,
                format_func=lambda d: cfg.get_depth_profile(d).label,
                help="Steuert Recherche-Tiefe und AI-Brain-Tier direkt: Free oder Paid.",
            )
        with col_lang:
            selected_lang = st.selectbox(
                "🌐 Sprache",
                options=["de", "en"],
                index=0 if cfg.default_language == "de" else 1,
                format_func=lambda code: "Deutsch" if code == "de" else "English",
            )

        submitted = st.form_submit_button(
            "🚀 Recherche starten",
            type="primary",
            width="stretch",
            disabled=not brain_ready,
        )

    if not submitted:
        return

    _handle_job_submission(
        settings=settings,
        repository=repository,
        topic=topic,
        focus_instructions=focus_instructions,
        depth=selected_depth,
        report_format=selected_format,
        language=selected_lang,
        notify_email=settings.email_to,
    )


def _handle_job_submission(
    settings: AppSettings,
    repository: ResearchRepository,
    topic: str,
    focus_instructions: str,
    depth: ResearchDepth,
    report_format: str,
    language: str,
    notify_email: str,
) -> None:
    try:
        validated = validate_research_request(
            topic=topic,
            focus_instructions=focus_instructions,
            depth=depth,
            language=language,
            notify_email=notify_email,
            report_format=report_format,
        )

        def _create_and_dispatch(on_progress: object) -> None:
            if callable(on_progress):
                on_progress(0.35, "Lege Recherche-Auftrag in der Datenbank an...")
            job = repository.create_job(validated)
            if callable(on_progress):
                on_progress(0.75, f"Starte {validated.depth.value.capitalize()}-Worker...")
            dispatcher = JobDispatcher(settings)
            dispatcher.dispatch(job.id, depth=validated.depth)
            if callable(on_progress):
                on_progress(1.0, "Gestartet – wechsle zur Live-Ansicht...")

        run_with_page_lock(
            title="🚀 Recherche wird gestartet",
            initial_text="Lege Auftrag an und starte Worker...",
            work_fn=_create_and_dispatch,
        )
        st.session_state["_force_nav_tab"] = "jobs"
        st.session_state["_jobs_tab_flash"] = "✅ Job erfolgreich gestartet."
        st.rerun()
    except InputValidationError as exc:
        st.error(f"Eingabefehler: {exc}")
    except DispatchError as exc:
        st.warning(f"In Queue gespeichert (Direktstart-Hinweis: {exc})")
    except ResearchBotError as exc:
        st.error(f"Fehler beim Starten: {exc}")
