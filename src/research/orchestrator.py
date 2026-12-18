"""Orchestrator: Steuert Recherchen mit 1:1 AI-Brain-Tier-Bindung (`free`/`paid`)."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Protocol

from src.config.constants import (
    AUTO_RESUME_COOLDOWN_SECONDS,
    CANCEL_WATCH_INTERVAL_SECONDS,
    FAST_RESUME_COOLDOWN_SECONDS,
    HEARTBEAT_INTERVAL_SECONDS,
    MAX_AUTO_JOB_RESUMES,
)
from src.config.domain_loader import render_prompt_template
from src.config.settings import AppSettings
from src.domain.domain_config import DomainConfig
from src.domain.enums import JobPhase, ResearchDepth
from src.domain.exceptions import JobCancelledError, ResearchBotError
from src.domain.models import (
    DepthProfile,
    ResearchJob,
    ResearchPlan,
    ResearchReport,
    SourceCitation,
    SubTopicFinding,
)
from src.research.brain_client import is_quota_error, sleep_with_cancel_check
from src.research.brain_gateway import ResearchLLMGateway, filter_supported_kwargs
from src.research.evidence_parser import extract_inline_citations
from src.research.fact_enricher import run_global_fact_enrichment
from src.research.investigator import build_focus_context, has_local_place_intent
from src.research.planner import create_research_plan, resolve_max_subtopics
from src.research.subtopic_runner import execute_subtopics_batch
from src.research.synthesizer import synthesize_final_report
from src.storage.base_repository import ResearchRepository

logger = logging.getLogger(__name__)


class ReportNotifier(Protocol):
    """Entkoppelte Benachrichtigungsschnittstelle für fertiggestellte Berichte."""

    def notify_report_ready(self, job: ResearchJob, report: ResearchReport) -> bool: ...


def _calculate_elapsed_seconds(started_at_iso: str | None) -> int:
    if not started_at_iso:
        return 1
    try:
        started_dt = datetime.fromisoformat(started_at_iso)
        if started_dt.tzinfo is None:
            started_dt = started_dt.replace(tzinfo=UTC)
        return max(1, int((datetime.now(UTC) - started_dt).total_seconds()))
    except ValueError:
        return 1


class ResearchOrchestrator:
    """Führt Recherche-Aufträge absturzsicher, checkpoint-fähig und im 1:1 AI-Brain-Tier aus."""

    def __init__(
        self,
        settings: AppSettings,
        repository: ResearchRepository,
        llm_gateway: ResearchLLMGateway,
        notifier: ReportNotifier | None = None,
        external_cancel_event: threading.Event | None = None,
        on_remote_cancel: Callable[[str], None] | None = None,
    ) -> None:
        self._settings = settings
        self._repo = repository
        self._llm = llm_gateway
        self._notifier = notifier
        self._cancel_event = external_cancel_event
        self._on_remote_cancel = on_remote_cancel
        self._job_cancel_event = threading.Event()
        self._cancel_check_lock = threading.Lock()
        self._last_db_cancel_check: float = 0.0

    def execute_job(self, job_id: str, worker_id: str = "worker") -> ResearchReport | None:
        """Beansprucht und verarbeitet einen Auftrag inkl. Live-Status & Selbstheilung."""
        self._job_cancel_event.clear()
        with self._cancel_check_lock:
            self._last_db_cancel_check = 0.0
        domain_cfg = self._repo.get_domain_config()
        claimed = self._repo.claim_job(
            job_id=job_id,
            worker_id=worker_id,
            stale_timeout_minutes=domain_cfg.stale_job_timeout_minutes,
        )
        if not claimed:
            logger.info("Job '%s' wird bereits verarbeitet oder ist nicht mehr aktiv.", job_id)
            return None

        stop_hb = threading.Event()
        hb_thread = threading.Thread(
            target=self._heartbeat_loop,
            args=(job_id, stop_hb),
            daemon=True,
            name=f"hb-{job_id}",
        )
        hb_thread.start()

        try:
            return self._execute_with_auto_resume(job_id)
        finally:
            stop_hb.set()
            hb_thread.join(timeout=1.0)

    def _heartbeat_loop(self, job_id: str, stop_event: threading.Event) -> None:
        last_hb = time.monotonic()
        while not stop_event.wait(timeout=CANCEL_WATCH_INTERVAL_SECONDS):
            try:
                if self._is_cancelled_fast(job_id):
                    self._job_cancel_event.set()
                    self._repo.mark_job_cancelled(job_id)
                    if self._on_remote_cancel is not None:
                        self._on_remote_cancel(job_id)
                    return
                now = time.monotonic()
                if now - last_hb >= HEARTBEAT_INTERVAL_SECONDS:
                    self._repo.touch_heartbeat(job_id)
                    last_hb = now
            except Exception as exc:
                logger.debug("Heartbeat-Tick für '%s' übersprungen: %s", job_id, exc)

    def _execute_with_auto_resume(self, job_id: str) -> ResearchReport | None:
        if self._repo.get_job(job_id) is None:
            return None

        for resume_idx in range(MAX_AUTO_JOB_RESUMES + 1):
            if self._is_cancelled_fast(job_id):
                self._repo.mark_job_cancelled(job_id)
                return None
            job = self._repo.get_job(job_id)
            if job is None:
                return None
            is_final_try = resume_idx >= MAX_AUTO_JOB_RESUMES
            try:
                report = self._run_pipeline(job, allow_partial_on_error=is_final_try)
                self._send_notification_if_configured(job.id, report)
                return report
            except JobCancelledError:
                logger.info("Job '%s' wurde durch Nutzer abgebrochen.", job_id)
                self._repo.mark_job_cancelled(job_id)
                return None
            except ResearchBotError as exc:
                if self._is_cancelled_fast(job_id):
                    self._repo.mark_job_cancelled(job_id)
                    return None
                if not is_final_try and not is_quota_error(exc):
                    self._schedule_in_worker_resume(job, resume_idx + 1, MAX_AUTO_JOB_RESUMES, exc)
                    continue
                logger.error("Fachlicher Fehler in Job '%s': %s", job_id, exc)
                self._repo.mark_job_failed(job_id, str(exc))
                return None
            except Exception as exc:
                if self._is_cancelled_fast(job_id):
                    self._repo.mark_job_cancelled(job_id)
                    return None
                logger.exception("Unerwarteter Fehler in Job '%s'", job_id)
                self._repo.mark_job_failed(
                    job_id,
                    f"Interner Verarbeitungsfehler ({type(exc).__name__}). Siehe Server-Logs.",
                )
                return None
        return None

    def _schedule_in_worker_resume(
        self,
        job: ResearchJob,
        attempt_no: int,
        max_resumes: int,
        exc: Exception,
    ) -> None:
        wait_sec = (
            FAST_RESUME_COOLDOWN_SECONDS
            if job.depth == ResearchDepth.FREE
            else AUTO_RESUME_COOLDOWN_SECONDS * attempt_no
        )
        logger.warning("Job '%s' temporäre Störung (%s) – Auto-Resume %d/%d...", job.id, exc, attempt_no, max_resumes)
        self._repo.update_progress(
            job_id=job.id,
            phase=JobPhase.INVESTIGATING,
            progress_percent=max(10, job.progress_percent),
            message=f"Temporäre Störung – setze ab Checkpoint fort ({attempt_no}/{max_resumes})...",
            live_status_override="🔄 Starte Wiederanlauf für offene Teilgebiete...",
        )
        sleep_with_cancel_check(wait_sec, lambda: self._check_alive(job.id))

    def _is_cancelled_fast(self, job_id: str) -> bool:
        if (self._cancel_event is not None and self._cancel_event.is_set()) or self._job_cancel_event.is_set():
            return True
        if self._repo.is_cancellation_requested(job_id):
            self._job_cancel_event.set()
            return True
        return False

    def _check_cancelled_only(self, job_id: str) -> None:
        if (self._cancel_event is not None and self._cancel_event.is_set()) or self._job_cancel_event.is_set():
            raise JobCancelledError(f"Abbruch für Job '{job_id}' angefordert.")
        now = time.monotonic()
        should_query_db = False
        with self._cancel_check_lock:
            if now - self._last_db_cancel_check >= CANCEL_WATCH_INTERVAL_SECONDS:
                self._last_db_cancel_check = now
                should_query_db = True
        if should_query_db and self._repo.is_cancellation_requested(job_id):
            self._job_cancel_event.set()
            raise JobCancelledError(f"Abbruch für Job '{job_id}' angefordert.")

    def _check_alive(self, job_id: str) -> None:
        if self._is_cancelled_fast(job_id):
            raise JobCancelledError(f"Abbruch für Job '{job_id}' angefordert.")
        self._repo.touch_heartbeat(job_id)

    def _emit_live_action(self, job_id: str, msg: str) -> None:
        self._check_cancelled_only(job_id)
        self._repo.update_live_action(job_id, msg)

    def _bind_gateway(self, job: ResearchJob) -> ResearchLLMGateway:
        if hasattr(self._llm, "for_job"):
            return self._llm.for_job(
                cancel_check=lambda: self._check_cancelled_only(job.id),
                on_action=lambda msg: self._emit_live_action(job.id, msg),
                language=job.language,
                tier=job.depth.value,
            )
        return self._llm

    def _run_pipeline(
        self,
        job: ResearchJob,
        allow_partial_on_error: bool = False,
    ) -> ResearchReport:
        domain_config = self._repo.get_domain_config()
        profile = domain_config.get_depth_profile(job.depth)
        _fmt_key, fmt_preset = domain_config.resolve_effective_format(
            job.topic, job.focus_instructions, job.report_format
        )
        checkpoint = self._repo.load_checkpoint(job.id)
        self._check_alive(job.id)

        llm = self._bind_gateway(job)
        plan = checkpoint.plan or self._run_planning_step(job, profile, llm, domain_config)

        baseline_md = checkpoint.baseline_markdown
        extra_citations: list[SourceCitation] = []
        if not baseline_md and profile.enable_deep_baseline and not fmt_preset.omit_wrapper_sections:
            baseline_md, base_cites = self._run_baseline_step(job, llm, domain_config)
            extra_citations.extend(base_cites)

        findings = execute_subtopics_batch(
            repository=self._repo,
            gateway=llm,
            job=job,
            plan=plan,
            profile=profile,
            existing_findings=checkpoint.findings,
            check_alive=lambda: self._check_alive(job.id),
            allow_partial_on_error=allow_partial_on_error,
            domain_config=domain_config,
        )

        enrichment_md = ""
        if profile.max_enrichment_queries > 0 and findings and not fmt_preset.omit_wrapper_sections:
            enrichment_md, enrich_cites = self._run_enrichment_step(
                job, findings, profile, llm, domain_config
            )
            extra_citations.extend(enrich_cites)

        self._check_alive(job.id)
        is_partial = len(findings) < len(plan.subtopics)
        synth_log = (
            f"Erstelle Teilergebnis-Bericht ({len(findings)}/{len(plan.subtopics)} Teilgebiete ausgewertet)..."
            if is_partial
            else "Synthetisiere detailreichen Bericht und Quellenverzeichnis..."
        )
        self._repo.update_progress(
            job_id=job.id,
            phase=JobPhase.SYNTHESIZING,
            progress_percent=90,
            message=synth_log,
            live_status_override="✍️ Verdichte alle erhobenen Fakten in den Bericht...",
        )

        refreshed_job = self._repo.get_job(job.id) or job
        warnings = getattr(llm, "get_warnings", lambda: [])()
        report = synthesize_final_report(
            gateway=llm,
            job=refreshed_job,
            plan=plan,
            findings=findings,
            baseline_markdown=baseline_md,
            verification_markdown=enrichment_md,
            extra_citations=extra_citations,
            duration_seconds=_calculate_elapsed_seconds(refreshed_job.started_at),
            on_action=lambda msg: self._emit_live_action(job.id, msg),
            profile=profile,
            domain_config=domain_config,
            warnings=warnings,
        )
        total_duration_seconds = _calculate_elapsed_seconds(refreshed_job.started_at)
        report_updates: dict[str, Any] = {"duration_seconds": total_duration_seconds}
        usage_fn = getattr(llm, "get_usage_summary", None)
        if callable(usage_fn):
            usage = usage_fn()
            report_updates.update(
                {
                    "estimated_cost_usd": usage.estimated_cost_usd,
                    "input_tokens": usage.input_tokens,
                    "output_tokens": usage.output_tokens,
                    "thought_tokens": usage.thought_tokens,
                }
            )
        report = report.model_copy(update=report_updates)
        self._check_alive(job.id)
        completion_note = (
            f"Mit Teilergebnis abgeschlossen ({len(findings)}/{len(plan.subtopics)} Teilgebiete)."
            if is_partial
            else None
        )
        self._repo.mark_job_completed(job.id, report, status_note=completion_note)
        return report

    def _run_planning_step(
        self,
        job: ResearchJob,
        profile: DepthProfile,
        gateway: ResearchLLMGateway,
        domain_config: DomainConfig,
    ) -> ResearchPlan:
        max_subtopics = resolve_max_subtopics(job, profile, domain_config)
        self._repo.update_progress(
            job_id=job.id,
            phase=JobPhase.PLANNING,
            progress_percent=8,
            message=f"Erstelle Recherche-Plan ({profile.label}, bis zu {max_subtopics} Teilgebiete)...",
            live_status_override=f"🧠 Entwerfe Suchstrategie (max. {max_subtopics} Fokusfragen)...",
        )
        plan = create_research_plan(gateway, job, profile, domain_config=domain_config)
        self._check_alive(job.id)
        self._repo.save_plan_checkpoint(job.id, plan)
        return plan

    def _run_baseline_step(
        self,
        job: ResearchJob,
        gateway: ResearchLLMGateway,
        domain_config: DomainConfig,
    ) -> tuple[str, list[SourceCitation]]:
        self._repo.update_progress(
            job_id=job.id,
            phase=JobPhase.DEEP_BASELINE,
            progress_percent=16,
            message="Führe Deep-Research-Voranalyse über AI-Brain aus...",
            live_status_override="🔬 AI-Brain erstellt Deep-Voranalyse & Primärdaten-Überblick...",
        )
        lang_name = "Deutsch" if job.language == "de" else "US English"
        sys_base = render_prompt_template(
            domain_config.prompts.deep_baseline_system_prompt,
            {"language": lang_name, "style_rules": domain_config.style.global_style_rules},
        )
        task_brief = render_prompt_template(
            domain_config.prompts.deep_baseline_prompt,
            {"topic": job.topic, "focus_block": build_focus_context(job, domain_config)},
        )
        clean_query = " ".join(job.topic.split())[:135]
        prefer_maps = has_local_place_intent(job.topic, job.focus_instructions)
        source_scope = "local" if prefer_maps else "general"
        try:
            baseline = gateway.generate_grounded(
                prompt=clean_query,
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
        except JobCancelledError:
            raise
        except ResearchBotError as exc:
            logger.warning("Deep-Voranalyse übersprungen (%s).", exc)
            return "", []

        self._check_alive(job.id)
        self._repo.save_baseline_checkpoint(job.id, baseline.text)
        return baseline.text, extract_inline_citations(baseline)

    def _run_enrichment_step(
        self,
        job: ResearchJob,
        findings: list[SubTopicFinding],
        profile: DepthProfile,
        gateway: ResearchLLMGateway,
        domain_config: DomainConfig,
    ) -> tuple[str, list[SourceCitation]]:
        self._repo.update_progress(
            job_id=job.id,
            phase=JobPhase.GAP_ANALYSIS,
            progress_percent=82,
            message="Prüfe Vollständigkeit & ergänze fehlende Detaildaten (Bewertungen, Preise, Adressen)...",
            live_status_override="🔍 AI-Brain ergänzt fehlende Detailfakten & Kennzahlen...",
        )
        return run_global_fact_enrichment(
            gateway=gateway,
            job=job,
            findings=findings,
            profile=profile,
            domain_config=domain_config,
            on_heartbeat=lambda: self._check_alive(job.id),
            on_action=lambda msg: self._emit_live_action(job.id, msg),
        )

    def _send_notification_if_configured(self, job_id: str, report: ResearchReport) -> None:
        if self._notifier is None or self._is_cancelled_fast(job_id):
            return
        completed_job = self._repo.get_job(job_id)
        if completed_job is None:
            return
        recipient = completed_job.notify_email or self._settings.email_to
        if recipient and self._notifier.notify_report_ready(completed_job, report):
            self._repo.mark_job_email_sent(job_id)
