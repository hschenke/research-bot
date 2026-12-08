"""Parallele, teilergebnisfähige Single-Pass-Ausführung einzelner Teilthemen."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed

from src.config.domain_loader import load_default_domain_config
from src.domain.domain_config import DomainConfig
from src.domain.enums import JobPhase, ResearchDepth
from src.domain.exceptions import JobCancelledError, ResearchBotError
from src.domain.models import (
    DepthProfile,
    ResearchJob,
    ResearchPlan,
    SubTopicFinding,
    SubTopicPlan,
)
from src.research.brain_client import is_quota_error
from src.research.brain_gateway import ResearchLLMGateway
from src.research.investigator import investigate_subtopic
from src.storage.base_repository import ResearchRepository

logger = logging.getLogger(__name__)


def resolve_subtopic_parallelism(
    depth: ResearchDepth,
    profile: DepthProfile | None = None,
    domain_config: DomainConfig | None = None,
) -> int:
    """Bestimmt die konfigurierte Anzahl paralleler Teilthemen-Worker pro Recherche-Tiefe."""
    if profile is not None:
        return max(1, profile.parallel_subtopics)
    cfg = domain_config or load_default_domain_config()
    return max(1, cfg.get_depth_profile(depth).parallel_subtopics)


def _scope_gateway_for_subtopic(
    gateway: ResearchLLMGateway,
    action_hook: Callable[[str], None],
) -> ResearchLLMGateway:
    if hasattr(gateway, "with_action_callback"):
        return gateway.with_action_callback(action_hook)
    return gateway


def execute_subtopics_batch(
    repository: ResearchRepository,
    gateway: ResearchLLMGateway,
    job: ResearchJob,
    plan: ResearchPlan,
    profile: DepthProfile,
    existing_findings: list[SubTopicFinding],
    check_alive: Callable[[], None],
    allow_partial_on_error: bool = False,
    domain_config: DomainConfig | None = None,
) -> list[SubTopicFinding]:
    """Verarbeitet offene Teilthemen parallel im Single-Pass mit Live-Status & Checkpoints."""
    cfg = domain_config or load_default_domain_config()
    completed: dict[int, SubTopicFinding] = {f.subtopic_index: f for f in existing_findings}
    total = max(1, len(plan.subtopics))
    pending = [st for st in plan.subtopics if st.index not in completed]
    if not pending:
        return [completed[idx] for idx in sorted(completed)]

    check_alive()
    workers = min(resolve_subtopic_parallelism(job.depth, profile, cfg), len(pending))
    first_live = f"[Teilgebiet {pending[0].index}/{total}] 🔎 Starte Recherche zu »{pending[0].title[:45]}«..."
    repository.update_progress(
        job_id=job.id,
        phase=JobPhase.INVESTIGATING,
        progress_percent=22 + int((len(completed) / total) * 58),
        message=f"Starte Single-Pass-Untersuchung von {len(pending)} Teilgebiet(en)...",
        live_status_override=first_live,
    )

    lock = threading.Lock()
    active_actions: dict[int, str] = {}
    first_error: ResearchBotError | None = None

    def _run_one(subtopic: SubTopicPlan) -> SubTopicFinding:
        check_alive()

        def _on_sub_action(detail: str) -> None:
            check_alive()
            formatted = f"[Teilgebiet {subtopic.index}/{total}] {detail}"
            with lock:
                active_actions[subtopic.index] = formatted
            repository.update_live_action(job.id, formatted)

        _on_sub_action(f"🔎 Analysiere »{subtopic.title[:42]}«...")
        scoped_gw = _scope_gateway_for_subtopic(gateway, _on_sub_action)
        return investigate_subtopic(
            gateway=scoped_gw,
            job=job,
            subtopic=subtopic,
            profile=profile,
            on_heartbeat=check_alive,
            domain_config=cfg,
        )

    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="subtopic")
    cancelled_early = False
    try:
        future_map = {pool.submit(_run_one, st): st for st in pending}
        for fut in as_completed(future_map):
            st = future_map[fut]
            try:
                finding = fut.result()
            except JobCancelledError:
                cancelled_early = True
                for other in future_map:
                    other.cancel()
                pool.shutdown(wait=False, cancel_futures=True)
                raise
            except ResearchBotError as exc:
                with lock:
                    active_actions.pop(st.index, None)
                    if first_error is None:
                        first_error = exc
                logger.warning("Teilgebiet %d ('%s') fehlgeschlagen: %s", st.index, st.title, exc)
                continue

            with lock:
                active_actions.pop(st.index, None)
                completed[st.index] = finding
                ordered = [completed[idx] for idx in sorted(completed)]
                repository.save_findings_checkpoint(job.id, ordered)
                pct = 22 + int((len(completed) / total) * 58)
                next_live = (
                    next(iter(active_actions.values()))
                    if active_actions
                    else (
                        "Alle Teilgebiete erhoben – bereite Bericht vor..."
                        if len(completed) >= total
                        else f"Bereite nächstes Teilgebiet ({len(completed) + 1}/{total}) vor..."
                    )
                )
                repository.update_progress(
                    job_id=job.id,
                    phase=JobPhase.INVESTIGATING,
                    progress_percent=pct,
                    message=f"Teilgebiet abgeschlossen ({len(completed)}/{total}): {st.title}",
                    live_status_override=next_live,
                )
    finally:
        if not cancelled_early:
            pool.shutdown(wait=True)

    can_use_partial = bool(completed) and (
        allow_partial_on_error or (first_error is not None and is_quota_error(first_error))
    )
    if first_error is not None and not can_use_partial:
        raise first_error

    return [completed[idx] for idx in sorted(completed)]
