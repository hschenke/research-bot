"""SQL-Injection-sichere Repository-Implementierung für SQLite und Turso."""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from src.config.constants import (
    DEFAULT_JOBS_LIST_LIMIT,
    DEFAULT_REPORTS_LIST_LIMIT,
    DEFAULT_STALE_JOB_MINUTES,
)
from src.domain.benchmark_models import BenchmarkRun, BenchmarkVerdict
from src.domain.domain_config import DomainConfig
from src.domain.enums import JobPhase, JobStatus
from src.domain.models import (
    ProgressLogEntry,
    ResearchJob,
    ResearchPlan,
    ResearchReport,
    ResearchRequest,
    SubTopicFinding,
)
from src.storage.base_repository import JobCheckpoint, ResearchRepository, utc_now_iso
from src.storage.benchmark_store import BenchmarkStore
from src.storage.config_store import DomainConfigStore
from src.storage.executor import SqlExecutor
from src.storage.job_lifecycle_store import JobLifecycleStore
from src.storage.report_store import CheckpointAndReportStore
from src.storage.row_mapper import map_row_to_job
from src.storage.schema import SCHEMA_STATEMENTS

logger = logging.getLogger(__name__)


def _stale_cutoff_iso(stale_timeout_minutes: int) -> str:
    """Berechnet den ISO-Grenzzeitpunkt für verwaiste Worker-Heartbeats."""
    minutes = max(1, stale_timeout_minutes)
    return (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat()


class SqlResearchRepository(ResearchRepository):
    """Gemeinsame, parametrisierte SQL-Implementierung ohne duplizierte Queries."""

    def __init__(self, executor: SqlExecutor) -> None:
        self._executor = executor
        self._report_store = CheckpointAndReportStore(executor)
        self._lifecycle_store = JobLifecycleStore(executor)
        self._config_store = DomainConfigStore(executor)
        self._benchmark_store = BenchmarkStore(executor)

    @property
    def backend_name(self) -> str:
        return self._executor.backend_name

    def initialize_schema(self) -> None:
        self._executor.execute_batch([(stmt, ()) for stmt in SCHEMA_STATEMENTS])
        migrations = (
            "ALTER TABLE research_jobs ADD COLUMN report_format TEXT NOT NULL DEFAULT 'compact'",
            "ALTER TABLE benchmark_runs ADD COLUMN free_job_id TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE benchmark_runs ADD COLUMN paid_job_id TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE research_reports ADD COLUMN estimated_cost_usd REAL",
            "ALTER TABLE research_reports ADD COLUMN input_tokens INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE research_reports ADD COLUMN output_tokens INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE research_reports ADD COLUMN thought_tokens INTEGER NOT NULL DEFAULT 0",
        )
        for alter_sql in migrations:
            try:
                self._executor.execute(alter_sql, ())
            except Exception as exc:
                logger.debug("Schema-Migration übersprungen (%s): %s", alter_sql, exc)
        self.cleanup_stuck_cancellations()

    def create_job(self, request: ResearchRequest) -> ResearchJob:
        job_id = uuid.uuid4().hex[:12]
        now_iso = utc_now_iso()
        initial_log = [
            ProgressLogEntry(
                timestamp_iso=now_iso,
                phase=JobPhase.QUEUED,
                message="Auftrag angelegt und in Warteschlange eingereiht.",
            ).model_dump()
        ]
        self._executor.execute(
            """
            INSERT INTO research_jobs (
                id, topic, focus_instructions, depth, report_format, language, notify_email,
                status, phase, progress_percent, status_message,
                progress_log_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job_id,
                request.topic,
                request.focus_instructions,
                request.depth.value,
                request.report_format,
                request.language,
                request.notify_email,
                JobStatus.QUEUED.value,
                JobPhase.QUEUED.value,
                0,
                "Wartet auf Hintergrund-Worker...",
                json.dumps(initial_log, ensure_ascii=False),
                now_iso,
            ),
        )
        created = self.get_job(job_id)
        if created is None:
            raise RuntimeError(f"Neu angelegter Job '{job_id}' konnte nicht gelesen werden.")
        return created

    def get_job(self, job_id: str) -> ResearchJob | None:
        res = self._executor.execute(
            "SELECT * FROM research_jobs WHERE id = ? LIMIT 1",
            (job_id.strip(),),
        )
        return map_row_to_job(res.rows[0]) if res.rows else None

    def list_jobs(
        self,
        statuses: tuple[JobStatus, ...] | None = None,
        limit: int = DEFAULT_JOBS_LIST_LIMIT,
    ) -> list[ResearchJob]:
        safe_limit = max(1, min(limit, 200))
        if statuses:
            placeholders = ", ".join("?" for _ in statuses)
            sql = (
                f"SELECT * FROM research_jobs WHERE status IN ({placeholders}) "  # noqa: S608
                "ORDER BY created_at DESC LIMIT ?"
            )
            params: tuple[str | int, ...] = tuple(s.value for s in statuses) + (safe_limit,)
        else:
            sql = "SELECT * FROM research_jobs ORDER BY created_at DESC LIMIT ?"
            params = (safe_limit,)

        res = self._executor.execute(sql, params)
        return [map_row_to_job(row) for row in res.rows]

    def count_jobs(self, statuses: tuple[JobStatus, ...] | None = None) -> int:
        if statuses:
            placeholders = ", ".join("?" for _ in statuses)
            sql = f"SELECT COUNT(*) AS cnt FROM research_jobs WHERE status IN ({placeholders})"  # noqa: S608
            params: tuple[str, ...] = tuple(s.value for s in statuses)
        else:
            sql = "SELECT COUNT(*) AS cnt FROM research_jobs"
            params = ()
        res = self._executor.execute(sql, params)
        return int(res.rows[0].get("cnt") or 0) if res.rows else 0

    def find_claimable_job_ids(
        self,
        stale_timeout_minutes: int = DEFAULT_STALE_JOB_MINUTES,
        limit: int = 5,
    ) -> list[str]:
        cutoff = _stale_cutoff_iso(stale_timeout_minutes)
        res = self._executor.execute(
            """
            SELECT id FROM research_jobs
            WHERE cancel_requested = 0
              AND (
                  status = 'queued'
                  OR (status = 'running' AND (heartbeat_at IS NULL OR heartbeat_at < ?))
              )
            ORDER BY created_at ASC
            LIMIT ?
            """,
            (cutoff, max(1, limit)),
        )
        return [str(row["id"]) for row in res.rows]

    def claim_job(
        self,
        job_id: str,
        worker_id: str,
        stale_timeout_minutes: int = DEFAULT_STALE_JOB_MINUTES,
    ) -> bool:
        now_iso = utc_now_iso()
        cutoff = _stale_cutoff_iso(stale_timeout_minutes)
        res = self._executor.execute(
            """
            UPDATE research_jobs
            SET status = 'running',
                worker_id = ?,
                started_at = COALESCE(started_at, ?),
                heartbeat_at = ?
            WHERE id = ?
              AND cancel_requested = 0
              AND (
                  status = 'queued'
                  OR (status = 'running' AND (heartbeat_at IS NULL OR heartbeat_at < ?))
              )
            """,
            (worker_id, now_iso, now_iso, job_id.strip(), cutoff),
        )
        return res.affected_rows == 1

    def update_progress(
        self,
        job_id: str,
        phase: JobPhase,
        progress_percent: int,
        message: str,
        live_status_override: str | None = None,
    ) -> None:
        self._lifecycle_store.append_progress_update(
            existing=self.get_job(job_id),
            job_id=job_id,
            phase=phase,
            progress_percent=progress_percent,
            message=message,
            live_status_override=live_status_override,
        )

    def update_live_action(
        self,
        job_id: str,
        action_message: str,
        progress_percent: int | None = None,
    ) -> None:
        self._lifecycle_store.update_live_action(
            job_id=job_id,
            action_message=action_message,
            progress_percent=progress_percent,
        )

    def touch_heartbeat(self, job_id: str) -> None:
        self._executor.execute(
            "UPDATE research_jobs SET heartbeat_at = ? WHERE id = ? AND cancel_requested = 0 AND status = 'running'",
            (utc_now_iso(), job_id.strip()),
        )

    def load_checkpoint(self, job_id: str) -> JobCheckpoint:
        return self._report_store.load_checkpoint(job_id)

    def save_plan_checkpoint(self, job_id: str, plan: ResearchPlan) -> None:
        self._report_store.save_plan_checkpoint(job_id, plan)

    def save_baseline_checkpoint(self, job_id: str, baseline_markdown: str) -> None:
        self._report_store.save_baseline_checkpoint(job_id, baseline_markdown)

    def save_findings_checkpoint(self, job_id: str, findings: list[SubTopicFinding]) -> None:
        self._report_store.save_findings_checkpoint(job_id, findings)

    def request_cancellation(self, job_id: str) -> bool:
        return self._lifecycle_store.cancel_immediately(self.get_job(job_id), job_id)

    def cleanup_stuck_cancellations(self) -> int:
        return self._lifecycle_store.cleanup_stuck_cancellations()

    def requeue_job_from_checkpoint(self, job_id: str) -> bool:
        return self._lifecycle_store.requeue_from_checkpoint(job_id)

    def is_cancellation_requested(self, job_id: str) -> bool:
        return self._lifecycle_store.is_cancellation_requested(job_id)

    def mark_job_completed(
        self,
        job_id: str,
        report: ResearchReport,
        status_note: str | None = None,
    ) -> None:
        self._report_store.persist_completed_report(job_id, report, status_note=status_note)

    def mark_job_email_sent(self, job_id: str) -> None:
        self._executor.execute(
            "UPDATE research_jobs SET email_sent = 1 WHERE id = ?",
            (job_id.strip(),),
        )

    def mark_job_failed(self, job_id: str, error_message: str) -> None:
        self._lifecycle_store.mark_failed(job_id, error_message)

    def mark_job_cancelled(self, job_id: str) -> None:
        self._lifecycle_store.mark_cancelled(job_id)

    def get_report(self, job_id: str) -> ResearchReport | None:
        return self._report_store.get_report(job_id)

    def get_report_costs(self, job_ids: Sequence[str]) -> dict[str, float]:
        return self._report_store.get_report_costs(job_ids)

    def list_reports(
        self,
        search_query: str = "",
        limit: int = DEFAULT_REPORTS_LIST_LIMIT,
    ) -> list[ResearchReport]:
        return self._report_store.list_reports(search_query=search_query, limit=limit)

    def delete_job_and_report(self, job_id: str) -> bool:
        return self._report_store.delete_job_and_report(job_id)

    def delete_jobs_by_status(
        self,
        statuses: tuple[JobStatus, ...] = (JobStatus.CANCELLED, JobStatus.FAILED),
    ) -> int:
        return self._lifecycle_store.delete_by_statuses(statuses)

    def get_domain_config(self) -> DomainConfig:
        return self._config_store.load_domain_config()

    def has_custom_domain_config(self) -> bool:
        return self._config_store.has_custom_overrides()

    def save_domain_config(self, config: DomainConfig) -> DomainConfig:
        return self._config_store.save_domain_config(config)

    def reset_domain_config(self) -> DomainConfig:
        return self._config_store.reset_domain_config()

    def create_benchmark_run(
        self,
        *,
        topic: str,
        focus_instructions: str,
        report_format: str,
        language: str,
        free_job_id: str,
        paid_job_id: str,
    ) -> BenchmarkRun:
        return self._benchmark_store.create_run(
            topic=topic,
            focus_instructions=focus_instructions,
            report_format=report_format,
            language=language,
            free_job_id=free_job_id,
            paid_job_id=paid_job_id,
        )

    def get_benchmark_run(self, run_id: str) -> BenchmarkRun | None:
        return self._benchmark_store.get_run(run_id)

    def list_benchmark_runs(self, limit: int = 30) -> list[BenchmarkRun]:
        return self._benchmark_store.list_runs(limit=limit)

    def save_benchmark_verdict(self, run_id: str, verdict: BenchmarkVerdict) -> None:
        self._benchmark_store.save_verdict(run_id, verdict)

    def delete_benchmark_run(self, run_id: str) -> bool:
        return self._benchmark_store.delete_run(run_id)

    def close(self) -> None:
        self._executor.close()
