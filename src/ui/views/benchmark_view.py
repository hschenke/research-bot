"""Tab 4: Benchmark-Testseite für parallele 2-Modi-Läufe (`Free` vs. `Paid`) und Ergebnisvergleich."""

from __future__ import annotations

import streamlit as st

from src.config.constants import UI_LIVE_REFRESH_INTERVAL
from src.config.domain_loader import load_default_domain_config
from src.config.settings import AppSettings
from src.domain.benchmark_models import (
    BENCHMARK_DEPTHS,
    BenchmarkRun,
    ModeComparisonSummary,
    parse_benchmark_verdict,
)
from src.domain.domain_config import DomainConfig
from src.domain.enums import AuthRole, JobStatus, ResearchDepth, WorkerMode
from src.domain.exceptions import InputValidationError, ResearchBotError
from src.domain.models import ResearchJob, ResearchReport
from src.research.benchmark_launcher import (
    delete_benchmark_run_and_jobs,
    launch_two_mode_benchmark,
    stop_benchmark_run,
)
from src.research.brain_client import build_stale_ai_brain_warning, is_ai_brain_configured
from src.research.mode_comparator import (
    build_comparison_summary,
    evaluate_benchmark_with_ai_brain,
)
from src.security.sanitization import validate_research_request
from src.storage.base_repository import ResearchRepository
from src.ui.date_formatter import format_datetime_german
from src.ui.launch_overlay import run_with_page_lock
from src.ui.views.benchmark_components import (
    render_ai_verdict,
    render_benchmark_header,
    render_comparison_matrix,
    render_full_report_comparison,
    render_mode_overview_cards,
    render_source_coverage,
)
from src.worker.dispatcher import JobDispatcher, resolve_effective_worker_mode


def render_benchmark_view(
    settings: AppSettings,
    repository: ResearchRepository,
    role: AuthRole,
    domain_config: DomainConfig | None = None,
) -> None:
    """Rendert die 2-Modi-Benchmark-Seite (`Free` vs. `Paid`) mit Startformular, Live-Fortschritt und Direktvergleich."""
    cfg = domain_config or repository.get_domain_config() or load_default_domain_config()
    render_benchmark_header()

    launch_warning = st.session_state.pop("_bm_launch_warning", None)
    if launch_warning:
        st.warning(f"Teilweiser Start-Hinweis: {launch_warning}")

    if role == AuthRole.ADMIN:
        _render_launch_form(settings=settings, repository=repository, cfg=cfg)

    runs = repository.list_benchmark_runs(limit=30)
    if not runs:
        st.info("Noch kein 2-Modi-Benchmark gestartet. Oben ein Thema eingeben, um Free und Paid direkt zu vergleichen.")
        return

    selected_run = _render_run_selector(
        runs=runs,
        settings=settings,
        repository=repository,
        role=role,
    )
    if selected_run is None:
        return

    jobs_by_depth, reports_by_depth, summary = _load_run_state(repository, selected_run)
    if summary.any_active:
        _render_live_benchmark_fragment(
            run=selected_run,
            settings=settings,
            repository=repository,
            role=role,
            cfg=cfg,
        )
    else:
        _render_benchmark_body(
            run=selected_run,
            jobs_by_depth=jobs_by_depth,
            reports_by_depth=reports_by_depth,
            summary=summary,
            repository=repository,
            role=role,
            cfg=cfg,
        )


def _render_launch_form(
    settings: AppSettings,
    repository: ResearchRepository,
    cfg: DomainConfig,
) -> None:
    brain_ready = is_ai_brain_configured()
    if not brain_ready:
        st.warning("Kein `AI_BRAIN_KEY` konfiguriert. Bitte in `.env` oder `st.secrets` hinterlegen.")
    elif (
        stale_notice := build_stale_ai_brain_warning(
            github_worker_active=resolve_effective_worker_mode(settings) == WorkerMode.GITHUB,
        )
    ):
        st.warning(stale_notice)

    format_keys = list(cfg.report_formats.keys())
    default_fmt_idx = (
        format_keys.index(cfg.default_report_format)
        if cfg.default_report_format in format_keys
        else 0
    )

    with (
        st.container(key="rb_launch_form_benchmark"),
        st.form("benchmark_launch_form", clear_on_submit=False),
    ):
        topic = st.text_input(
            "Test-Thema für Free & Paid *",
            placeholder="z. B. Beste japanische Restaurants in Berlin Mitte",
            max_chars=300,
        )
        focus_instructions = st.text_area(
            "Fokus & Vorgaben (optional)",
            placeholder="z. B. Fokus auf Bewertungen, Preise in EUR, Adresse und Website-Links",
            height=72,
            max_chars=2000,
        )
        col_fmt, col_lang = st.columns(2)
        with col_fmt:
            selected_format = st.selectbox(
                "Berichtsformat",
                options=format_keys,
                index=default_fmt_idx,
                format_func=lambda k: cfg.report_formats[k].label,
                key="bm_format_select",
            )
        with col_lang:
            selected_lang = st.selectbox(
                "Sprache",
                options=["de", "en"],
                index=0 if cfg.default_language == "de" else 1,
                format_func=lambda code: "Deutsch" if code == "de" else "English",
                key="bm_lang_select",
            )
        submitted = st.form_submit_button(
            "Free & Paid starten",
            type="primary",
            width="stretch",
            disabled=not brain_ready,
        )

    if not submitted:
        return

    try:
        validate_research_request(
            topic=topic,
            focus_instructions=focus_instructions,
            depth=ResearchDepth.FREE,
            language=selected_lang,
            notify_email="",
            report_format=selected_format,
        )
        run, warnings = run_with_page_lock(
            title="🧪 Benchmark wird gestartet",
            initial_text="Lege Free- und Paid-Aufträge an...",
            work_fn=lambda on_progress: launch_two_mode_benchmark(
                settings=settings,
                repository=repository,
                topic=topic,
                focus_instructions=focus_instructions,
                report_format=selected_format,
                language=selected_lang,
                notify_email="",
                on_progress=on_progress,
            ),
        )
        st.session_state["_force_benchmark_id"] = run.id
        st.query_params["benchmark_id"] = run.id
        if warnings:
            st.session_state["_bm_launch_warning"] = "; ".join(warnings)
        st.rerun()
    except InputValidationError as exc:
        st.error(f"Eingabefehler: {exc}")
    except ResearchBotError as exc:
        st.error(f"Fehler beim Benchmark-Start: {exc}")


def _render_run_selector(
    runs: list[BenchmarkRun],
    settings: AppSettings,
    repository: ResearchRepository,
    role: AuthRole,
) -> BenchmarkRun | None:
    preselected = str(st.query_params.get("benchmark_id", "") or "").strip()
    runs_by_id = {r.id: r for r in runs}
    run_ids = list(runs_by_id.keys())
    default_idx = run_ids.index(preselected) if preselected in run_ids else 0

    forced_id = st.session_state.pop("_force_benchmark_id", None)
    if forced_id in runs_by_id:
        st.session_state["bm_run_selector"] = forced_id
    elif st.session_state.get("bm_run_selector") not in runs_by_id:
        st.session_state["bm_run_selector"] = run_ids[default_idx]

    col_sel, col_actions = st.columns([3.6, 1.4], vertical_alignment="bottom")
    with col_sel:
        selected_id = st.selectbox(
            f"Gespeicherte Benchmarks ({len(runs)})",
            options=run_ids,
            format_func=lambda rid: (
                f"{runs_by_id[rid].topic} ({format_datetime_german(runs_by_id[rid].created_at)})"
            ),
            key="bm_run_selector",
        )
    if selected_id is None or selected_id not in runs_by_id:
        return None
    selected = runs_by_id[selected_id]

    if st.query_params.get("benchmark_id") != selected.id:
        st.query_params["benchmark_id"] = selected.id

    with col_actions:
        if role == AuthRole.ADMIN and st.button(
            "Benchmark löschen",
            key=f"bm_del_{selected.id}",
            width="stretch",
        ):
            delete_benchmark_run_and_jobs(selected, repository, settings)
            st.session_state.pop("bm_run_selector", None)
            if "benchmark_id" in st.query_params:
                del st.query_params["benchmark_id"]
            st.rerun()
    return selected


def _load_run_state(
    repository: ResearchRepository,
    run: BenchmarkRun,
) -> tuple[
    dict[ResearchDepth, ResearchJob | None],
    dict[ResearchDepth, ResearchReport | None],
    ModeComparisonSummary,
]:
    jobs_by_depth: dict[ResearchDepth, ResearchJob | None] = {}
    reports_by_depth: dict[ResearchDepth, ResearchReport | None] = {}
    for depth, job_id in run.job_ids_by_depth().items():
        jobs_by_depth[depth] = repository.get_job(job_id)
        reports_by_depth[depth] = repository.get_report(job_id)
    summary = build_comparison_summary(jobs_by_depth, reports_by_depth)
    return jobs_by_depth, reports_by_depth, summary


@st.fragment(run_every=UI_LIVE_REFRESH_INTERVAL)
def _render_live_benchmark_fragment(
    run: BenchmarkRun,
    settings: AppSettings,
    repository: ResearchRepository,
    role: AuthRole,
    cfg: DomainConfig,
) -> None:
    """Aktualisiert laufende 2-Modi-Benchmarks automatisch alle 3 Sekunden bis zum Abschluss."""
    JobDispatcher(settings).auto_recover_stale_jobs(repository)
    jobs_by_depth, reports_by_depth, summary = _load_run_state(repository, run)
    if not summary.any_active:
        st.rerun()
        return

    col_info, col_stop = st.columns([4, 1], vertical_alignment="center")
    with col_info:
        st.caption("Benchmark läuft aktiv. Automatische Aktualisierung alle 3 Sekunden.")
    with col_stop:
        if role == AuthRole.ADMIN and st.button(
            "Alle stoppen",
            key=f"bm_stop_{run.id}",
            width="stretch",
        ):
            stop_benchmark_run(run, repository, settings)
            st.rerun()

    _render_benchmark_body(
        run=run,
        jobs_by_depth=jobs_by_depth,
        reports_by_depth=reports_by_depth,
        summary=summary,
        repository=repository,
        role=role,
        cfg=cfg,
    )


def _render_benchmark_body(
    run: BenchmarkRun,
    jobs_by_depth: dict[ResearchDepth, ResearchJob | None],
    reports_by_depth: dict[ResearchDepth, ResearchReport | None],
    summary: ModeComparisonSummary,
    repository: ResearchRepository,
    role: AuthRole,
    cfg: DomainConfig,
) -> None:
    _render_live_or_error_bars(jobs_by_depth)
    render_mode_overview_cards(summary, jobs_by_depth, cfg)
    render_comparison_matrix(summary, cfg)
    _render_verdict_section(run, reports_by_depth, summary, repository, role)

    if any(rep is not None for rep in reports_by_depth.values()):
        render_source_coverage(summary)
        render_full_report_comparison(run, jobs_by_depth, reports_by_depth)


def _render_live_or_error_bars(jobs_by_depth: dict[ResearchDepth, ResearchJob | None]) -> None:
    for depth in BENCHMARK_DEPTHS:
        job = jobs_by_depth.get(depth)
        if job is None:
            continue
        if job.status in {JobStatus.QUEUED, JobStatus.RUNNING}:
            st.progress(
                job.progress_percent / 100.0,
                text=f"{depth.value.capitalize()}: {job.progress_percent}% ({job.status_message})",
            )
        elif job.status == JobStatus.FAILED and job.error_message:
            st.error(f"{depth.value.capitalize()} fehlgeschlagen: {job.error_message}")


def _render_verdict_section(
    run: BenchmarkRun,
    reports_by_depth: dict[ResearchDepth, ResearchReport | None],
    summary: ModeComparisonSummary,
    repository: ResearchRepository,
    role: AuthRole,
) -> None:
    verdict = parse_benchmark_verdict(run.ai_verdict_json)
    if verdict is not None:
        render_ai_verdict(verdict)
        if role == AuthRole.ADMIN and summary.all_completed and st.button(
            "KI-Vergleich neu bewerten",
            key=f"bm_rejudge_{run.id}",
        ):
            _generate_and_save_verdict(run, reports_by_depth, summary, repository)
        return

    if not summary.all_completed:
        return

    if (
        role == AuthRole.ADMIN
        and is_ai_brain_configured()
        and st.button(
            "KI-Vergleich mit AI-Brain erstellen",
            type="primary",
            key=f"bm_judge_{run.id}",
        )
    ):
        _generate_and_save_verdict(run, reports_by_depth, summary, repository)


def _generate_and_save_verdict(
    run: BenchmarkRun,
    reports_by_depth: dict[ResearchDepth, ResearchReport | None],
    summary: ModeComparisonSummary,
    repository: ResearchRepository,
) -> None:
    completed_reports = {
        depth: rep for depth, rep in reports_by_depth.items() if rep is not None
    }
    try:
        def _run_verdict(on_progress: object) -> None:
            if callable(on_progress):
                on_progress(0.25, "AI-Brain vergleicht beide Berichte (Free vs. Paid)...")
            verdict = evaluate_benchmark_with_ai_brain(run, completed_reports, summary)
            if callable(on_progress):
                on_progress(0.85, "Speichere Vergleichsurteil...")
            repository.save_benchmark_verdict(run.id, verdict)

        run_with_page_lock(
            title="🧠 KI-Vergleich läuft",
            initial_text="AI-Brain vergleicht beide Berichte (Free vs. Paid)...",
            work_fn=_run_verdict,
        )
        st.rerun()
    except ResearchBotError as exc:
        st.error(f"KI-Vergleich fehlgeschlagen: {exc}")
