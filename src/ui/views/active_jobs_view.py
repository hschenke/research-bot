"""Tab 2: Live-Monitoring laufender Jobs inkl. Live-Status, Stop & History."""

from __future__ import annotations

from datetime import datetime

import streamlit as st

from src.config.constants import UI_LIVE_REFRESH_INTERVAL
from src.config.domain_loader import load_default_domain_config
from src.config.settings import AppSettings
from src.domain.domain_config import DomainConfig
from src.domain.enums import AuthRole, JobStatus, ResearchDepth
from src.domain.models import ResearchJob
from src.notifications.email_renderer import format_duration_human
from src.research.mode_comparator import format_cost_usd
from src.storage.base_repository import ResearchRepository
from src.ui.date_formatter import format_datetime_german
from src.worker.dispatcher import JobDispatcher

ACTIVE_JOB_STATUSES: tuple[JobStatus, ...] = (JobStatus.RUNNING, JobStatus.QUEUED)
RECENT_FINISHED_LIMIT: int = 10

_STATUS_BADGES: dict[JobStatus, str] = {
    JobStatus.QUEUED: "🕒 Queued",
    JobStatus.RUNNING: "⚡ Running",
    JobStatus.COMPLETED: "✅ Done",
    JobStatus.FAILED: "❌ Failed",
    JobStatus.CANCELLED: "⏹️ Cancelled",
}


def render_active_jobs_view(
    settings: AppSettings,
    repository: ResearchRepository,
    role: AuthRole,
    domain_config: DomainConfig | None = None,
) -> None:
    """Zeigt aktive Jobs; schaltet Auto-Refresh nur ein, wenn tatsächlich Jobs aktiv sind."""
    flash_msg = st.session_state.pop("_jobs_tab_flash", None)
    if flash_msg:
        st.success(str(flash_msg))
    warn_msg = st.session_state.pop("_jobs_tab_warning", None)
    if warn_msg:
        st.warning(str(warn_msg))

    cfg = domain_config or repository.get_domain_config() or load_default_domain_config()
    active_count = repository.count_jobs(statuses=ACTIVE_JOB_STATUSES)
    if active_count > 0:
        _render_live_jobs_fragment(settings=settings, repository=repository, role=role, cfg=cfg)
    else:
        _render_idle_jobs_view(settings=settings, repository=repository, role=role, cfg=cfg)


def _render_idle_jobs_view(
    settings: AppSettings,
    repository: ResearchRepository,
    role: AuthRole,
    cfg: DomainConfig,
) -> None:
    """Rendert die Ruheansicht ohne periodische Polling-WebSockets."""
    dispatcher = JobDispatcher(settings)
    dispatcher.auto_recover_stale_jobs(repository)

    col_head, col_btn = st.columns([4, 1], vertical_alignment="center")
    with col_head:
        st.caption("⏸️ Keine aktiven Jobs · Auto-Refresh pausiert")
    with col_btn:
        if st.button("🔄 Refresh", key="idle_check_btn", width="stretch"):
            st.rerun()

    recent_finished = repository.list_jobs(
        statuses=(JobStatus.FAILED, JobStatus.CANCELLED, JobStatus.COMPLETED),
        limit=RECENT_FINISHED_LIMIT,
    )
    if recent_finished:
        _render_recent_finished_section(
            recent_finished, settings, repository, role, cfg, has_active=False
        )
    else:
        st.info("Noch keine Jobs vorhanden.")


@st.fragment(run_every=UI_LIVE_REFRESH_INTERVAL)
def _render_live_jobs_fragment(
    settings: AppSettings,
    repository: ResearchRepository,
    role: AuthRole,
    cfg: DomainConfig,
) -> None:
    """Rendert die Live-Aktualisierung (alle 3s) ausschließlich bei aktiven Jobs."""
    dispatcher = JobDispatcher(settings)
    dispatcher.auto_recover_stale_jobs(repository)

    active_jobs = repository.list_jobs(statuses=ACTIVE_JOB_STATUSES, limit=50)
    if not active_jobs:
        st.rerun()
        return

    col_head, col_btn = st.columns([4, 1], vertical_alignment="center")
    with col_head:
        st.caption(f"🟢 **Live ({len(active_jobs)})** · Auto-Refresh (3s)")
    with col_btn:
        if st.button("🔄 Refresh", key="live_check_btn", width="stretch"):
            st.rerun(scope="fragment")

    for job in active_jobs:
        _render_active_job_card(
            job=job,
            repository=repository,
            dispatcher=dispatcher,
            role=role,
            cfg=cfg,
        )

    recent_finished = repository.list_jobs(
        statuses=(JobStatus.FAILED, JobStatus.CANCELLED, JobStatus.COMPLETED),
        limit=RECENT_FINISHED_LIMIT,
    )
    if recent_finished:
        _render_recent_finished_section(
            recent_finished, settings, repository, role, cfg, has_active=True
        )


def _render_recent_finished_section(
    recent_finished: list[ResearchJob],
    settings: AppSettings,
    repository: ResearchRepository,
    role: AuthRole,
    cfg: DomainConfig,
    has_active: bool,
) -> None:
    """Zeigt die letzten bis zu 10 Jobs mit kompakter Status- und Laufzeitzeile."""
    with st.expander(f"🕓 History ({len(recent_finished)})", expanded=not has_active):
        has_failed_or_cancelled = any(
            j.status in {JobStatus.FAILED, JobStatus.CANCELLED} for j in recent_finished
        )
        if (
            role == AuthRole.ADMIN
            and has_failed_or_cancelled
            and st.button(
                "🧹 Failed/Cancelled löschen",
                key="purge_failed_cancelled_jobs",
            )
        ):
            repository.delete_jobs_by_status((JobStatus.CANCELLED, JobStatus.FAILED))
            st.rerun()

        paid_completed_ids = [
            j.id
            for j in recent_finished
            if j.status == JobStatus.COMPLETED and j.depth == ResearchDepth.PAID
        ]
        costs_by_job = repository.get_report_costs(paid_completed_ids) if paid_completed_ids else {}

        for job in recent_finished:
            _render_recent_job_card(
                job=job,
                settings=settings,
                repository=repository,
                role=role,
                cfg=cfg,
                estimated_cost_usd=costs_by_job.get(job.id),
            )


def _compute_job_duration_label(job: ResearchJob) -> str:
    """Berechnet die tatsächliche Laufzeit des Auftrags in menschenlesbarem Format."""
    start_iso = job.started_at or job.created_at
    if start_iso and job.completed_at:
        try:
            start_dt = datetime.fromisoformat(start_iso.replace("Z", "+00:00"))
            end_dt = datetime.fromisoformat(job.completed_at.replace("Z", "+00:00"))
            diff_seconds = int((end_dt - start_dt).total_seconds())
            if diff_seconds >= 0:
                return format_duration_human(diff_seconds)
        except (ValueError, TypeError):
            pass
    return "-"


def _build_job_caption(
    job: ResearchJob,
    cfg: DomainConfig,
    *,
    include_duration: bool = False,
    estimated_cost_usd: float | None = None,
) -> str:
    """Erstellt die kompakte Metadaten-Zeile einer Job-Karte (inkl. Kosten bei Paid-Läufen)."""
    profile = cfg.get_depth_profile(job.depth)
    badge = _STATUS_BADGES.get(job.status, job.status.value)
    _fmt_key, fmt_preset = cfg.resolve_effective_format(
        job.topic, job.focus_instructions, job.report_format
    )
    parts = [badge]
    if include_duration:
        parts.append(f"⏱️ {_compute_job_duration_label(job)}")
    parts.append(profile.label)
    if job.depth == ResearchDepth.PAID and estimated_cost_usd is not None:
        parts.append(f"💵 {format_cost_usd(estimated_cost_usd)}")
    parts.extend([fmt_preset.label, format_datetime_german(job.created_at)])
    return " · ".join(parts)


def _render_recent_job_card(
    job: ResearchJob,
    settings: AppSettings,
    repository: ResearchRepository,
    role: AuthRole,
    cfg: DomainConfig,
    *,
    estimated_cost_usd: float | None = None,
) -> None:
    """Rendert eine kompakte Karte für vergangene Jobs."""
    is_completed = job.status == JobStatus.COMPLETED

    with st.container(border=True):
        col_main, col_actions = st.columns([3.7, 1.3], vertical_alignment="center")
        with col_main:
            st.markdown(f"**{job.topic}**")
            st.caption(
                _build_job_caption(
                    job,
                    cfg,
                    include_duration=True,
                    estimated_cost_usd=estimated_cost_usd,
                )
            )
        with col_actions:
            _render_finished_job_actions(
                job=job,
                settings=settings,
                repository=repository,
                role=role,
                is_completed=is_completed,
            )

        if job.error_message and not is_completed:
            st.error(f"Error: {job.error_message}")


def _render_finished_job_actions(
    job: ResearchJob,
    settings: AppSettings,
    repository: ResearchRepository,
    role: AuthRole,
    is_completed: bool,
) -> None:
    """Verwaltungsaktionen für abgeschlossene oder abgebrochene Jobs."""
    if is_completed:
        col_view, col_del = st.columns([1.3, 0.9])
        with col_view:
            if st.button("📄 Report", key=f"view_rep_{job.id}", width="stretch"):
                st.query_params["tab"] = "reports"
                st.query_params["job_id"] = job.id
                st.session_state["_force_nav_tab"] = "reports"
                st.rerun()
        with col_del:
            if role == AuthRole.ADMIN and st.button(
                "🗑️",
                key=f"del_done_{job.id}",
                help="Job & Report löschen",
                width="stretch",
            ):
                repository.delete_job_and_report(job.id)
                st.rerun()
        return

    if role == AuthRole.ADMIN:
        col_res, col_del = st.columns(2)
        with col_res:
            if st.button("🔁", key=f"retry_{job.id}", help="Resume Job", width="stretch"):
                _resume_interrupted_job(job, settings, repository)
                _stay_on_jobs_tab_and_rerun()
        with col_del:
            if st.button("🗑️", key=f"del_fin_{job.id}", help="Delete Job", width="stretch"):
                repository.delete_job_and_report(job.id)
                st.rerun()


def _render_active_job_card(
    job: ResearchJob,
    repository: ResearchRepository,
    dispatcher: JobDispatcher,
    role: AuthRole,
    cfg: DomainConfig,
) -> None:
    """Rendert die Live-Karte eines aktuell laufenden Jobs."""
    with st.container(border=True):
        top_left, top_right = st.columns([3.5, 1.5], vertical_alignment="center")
        with top_left:
            st.markdown(f"**{job.topic}**")
            st.caption(_build_job_caption(job, cfg, include_duration=False))
        with top_right:
            if role == AuthRole.ADMIN:
                _render_active_admin_actions(job, repository, dispatcher)

        st.progress(job.progress_percent / 100.0, text=f"{job.progress_percent}% – {job.status_message}")

        if job.progress_log:
            with st.expander("📜 Live-Log", expanded=False):
                for entry in reversed(job.progress_log[-15:]):
                    log_time = format_datetime_german(entry.timestamp_iso)
                    st.text(f"[{log_time}] ({entry.phase.value}) {entry.message}")


def _render_active_admin_actions(
    job: ResearchJob,
    repository: ResearchRepository,
    dispatcher: JobDispatcher,
) -> None:
    btn_stop, btn_del = st.columns(2)
    is_remote = job.worker_id.startswith("gh-run-")
    with btn_stop:
        if st.button(
            "⏹️ Stop",
            key=f"cancel_{job.id}",
            width="stretch",
            help="Sofort stoppen",
        ):
            repository.request_cancellation(job.id)
            warn = dispatcher.stop_job_execution(
                job.id,
                worker_id=job.worker_id,
                async_remote=not is_remote,
            )
            if warn:
                st.session_state["_jobs_tab_warning"] = warn
            _stay_on_jobs_tab_and_rerun()
    with btn_del:
        if st.button(
            "🗑️",
            key=f"del_active_{job.id}",
            width="stretch",
            help="Stoppen & löschen",
        ):
            repository.request_cancellation(job.id)
            warn = dispatcher.stop_job_execution(
                job.id,
                worker_id=job.worker_id,
                async_remote=not is_remote,
            )
            if warn:
                st.session_state["_jobs_tab_warning"] = warn
            repository.delete_job_and_report(job.id)
            _stay_on_jobs_tab_and_rerun()


def _stay_on_jobs_tab_and_rerun() -> None:
    st.session_state["_force_nav_tab"] = "jobs"
    st.rerun()


def _resume_interrupted_job(
    job: ResearchJob,
    settings: AppSettings,
    repository: ResearchRepository,
) -> None:
    """Reiht einen unterbrochenen Auftrag unter Erhalt seiner Checkpoints erneut ein."""
    if repository.requeue_job_from_checkpoint(job.id):
        dispatcher = JobDispatcher(settings)
        dispatcher.dispatch(job.id, depth=job.depth)
