"""CLI-Entrypoint für GitHub Actions und Cron-Watchdog (`python -m src.worker.cli_worker`)."""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading

from src.config.constants import CLI_CANCEL_HARD_EXIT_GRACE_SECONDS
from src.config.settings import load_app_settings
from src.domain.enums import JobStatus
from src.notifications.notifier import EmailNotifier
from src.research.brain_client import is_ai_brain_configured
from src.research.brain_gateway import create_research_gateway
from src.research.orchestrator import ResearchOrchestrator
from src.storage.factory import create_repository


def _configure_logging() -> None:
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    )


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Hintergrund-Worker für langlaufende Research-Bot-Aufträge."
    )
    parser.add_argument(
        "--job-id",
        type=str,
        default="",
        help="Spezifische Job-ID zur sofortigen Verarbeitung.",
    )
    parser.add_argument(
        "--max-jobs",
        type=int,
        default=3,
        help="Maximale Anzahl wartender/verwaister Jobs bei einem Watchdog-Durchlauf.",
    )
    return parser.parse_args(argv)


def run_worker_cli(argv: list[str] | None = None) -> int:
    """Führt einen einzelnen Job oder alle fälligen Warteschlangen-Jobs über AI-Brain aus."""
    _configure_logging()
    args = _parse_args(argv)
    logger = logging.getLogger("src.worker.cli_worker")

    settings = load_app_settings()
    if not is_ai_brain_configured():
        logger.error("Abbruch: AI_BRAIN_KEY ist nicht gesetzt.")
        return 1

    repo = create_repository(settings, initialize=True)
    worker_id = f"gh-run-{os.getenv('GITHUB_RUN_ID', 'cli')}"
    gateway = None
    exit_timer: threading.Timer | None = None
    timer_lock = threading.Lock()

    def _on_remote_cancel(cancelled_job_id: str) -> None:
        nonlocal exit_timer
        logger.warning(
            "Remote-Abbruch für Job '%s' erkannt – beende Worker-Prozess kurzfristig.",
            cancelled_job_id,
        )
        if "PYTEST_CURRENT_TEST" in os.environ:
            return
        with timer_lock:
            if exit_timer is None:
                exit_timer = threading.Timer(
                    CLI_CANCEL_HARD_EXIT_GRACE_SECONDS,
                    lambda: os._exit(0),
                )
                exit_timer.daemon = True
                exit_timer.start()

    try:
        raw_ids = (
            [args.job_id.strip()]
            if args.job_id.strip()
            else repo.find_claimable_job_ids(
                stale_timeout_minutes=repo.get_domain_config().stale_job_timeout_minutes,
                limit=max(1, args.max_jobs),
            )
        )

        active_ids: list[str] = []
        for cid in raw_ids:
            job = repo.get_job(cid)
            if job is None or job.cancel_requested or job.status not in {JobStatus.QUEUED, JobStatus.RUNNING}:
                logger.info("Überspringe bereits abgebrochenen oder inaktiven Job '%s'.", cid)
                continue
            active_ids.append(cid)

        if not active_ids:
            logger.info("Keine wartenden oder aktiven Recherche-Aufträge vorhanden.")
            return 0

        gateway = create_research_gateway()
        notifier = EmailNotifier(settings)
        orchestrator = ResearchOrchestrator(
            settings=settings,
            repository=repo,
            llm_gateway=gateway,
            notifier=notifier,
            on_remote_cancel=_on_remote_cancel,
        )

        for current_id in active_ids:
            logger.info("Starte Verarbeitung von Auftrag '%s' (Worker: %s)...", current_id, worker_id)
            orchestrator.execute_job(job_id=current_id, worker_id=worker_id)
        return 0
    finally:
        with timer_lock:
            if exit_timer is not None:
                exit_timer.cancel()
        if gateway is not None:
            gateway.close()
        repo.close()


if __name__ == "__main__":
    raise SystemExit(run_worker_cli())
