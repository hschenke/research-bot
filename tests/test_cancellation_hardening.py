"""Tests für sofortigen, mehrstufigen Abbruch bei laufenden Recherchen & Workern."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest
from ai_brain import BrainGenerationResult, BrainTier
from src.config.settings import AppSettings
from src.domain.enums import JobStatus, ResearchDepth
from src.domain.exceptions import JobCancelledError
from src.domain.models import (
    DepthProfile,
    ResearchPlan,
    ResearchRequest,
    SubTopicPlan,
)
from src.research.brain_gateway import BrainResearchGateway, GroundedGeneration
from src.research.orchestrator import ResearchOrchestrator
from src.research.subtopic_runner import execute_subtopics_batch
from src.storage.executor import SqliteExecutor
from src.storage.repository import SqlResearchRepository
from src.worker.cli_worker import run_worker_cli


class _BrainWithoutCancelCheck:
    """Fake-Brain ohne explizites `cancel_check`-Argument – testet `on_action`-Abbruch & Kein-Fallback."""

    def __init__(self, *, trigger_cancel: threading.Event) -> None:
        self._trigger = trigger_cancel
        self.generate_text_calls = 0

    def ask(
        self,
        query: str,
        *,
        tier: BrainTier | str = BrainTier.STANDARD,
        language: str = "de",
        system_instruction: str = "",
        use_maps: bool | None = None,
        on_action: Any = None,
    ) -> BrainGenerationResult:
        _ = (query, tier, language, system_instruction, use_maps)
        self._trigger.set()
        if on_action is not None:
            on_action("🔎 Suche läuft...")
        return BrainGenerationResult(
            text="Darf bei Abbruch nicht mehr erscheinen",
            tier=BrainTier.STANDARD,
            model_used="mock",
        )

    def generate_text(
        self,
        prompt: str,
        *,
        tier: BrainTier | str = BrainTier.FAST,
        system_instruction: str = "",
        on_action: Any = None,
    ) -> BrainGenerationResult:
        _ = (prompt, tier, system_instruction, on_action)
        self.generate_text_calls += 1
        return BrainGenerationResult(text="Fallback", tier=BrainTier.FAST, model_used="mock")


class _BrainWithCancelCheck:
    """Fake-Brain mit explizitem `cancel_check`-Parameter (wie künftiges `ai_brain`)."""

    def __init__(self) -> None:
        self.received_cancel_check: Any = None

    def ask(
        self,
        query: str,
        *,
        tier: BrainTier | str = BrainTier.STANDARD,
        language: str = "de",
        system_instruction: str = "",
        use_maps: bool | None = None,
        on_action: Any = None,
        cancel_check: Any = None,
    ) -> BrainGenerationResult:
        _ = (query, tier, language, system_instruction, use_maps, on_action)
        self.received_cancel_check = cancel_check
        if cancel_check is not None:
            cancel_check()
        return BrainGenerationResult(text="OK", tier=BrainTier.STANDARD, model_used="mock")


def test_gateway_cancels_inside_ask_via_on_action_without_text_fallback() -> None:
    cancelled = threading.Event()
    brain = _BrainWithoutCancelCheck(trigger_cancel=cancelled)

    def _check() -> None:
        if cancelled.is_set():
            raise JobCancelledError("Sofort-Abbruch")

    gateway = BrainResearchGateway(brain=brain, tier="standard", cancel_check=_check)
    with pytest.raises(JobCancelledError):
        gateway.generate_grounded("Testfrage", "System")

    assert brain.generate_text_calls == 0


def test_gateway_forwards_cancel_check_only_when_supported() -> None:
    brain = _BrainWithCancelCheck()
    called = {"count": 0}

    def _check() -> None:
        called["count"] += 1

    gateway = BrainResearchGateway(brain=brain, tier="fast", cancel_check=_check)
    res = gateway.generate_grounded("Testfrage", "System")
    assert res.text == "OK"
    assert callable(brain.received_cancel_check)
    assert called["count"] >= 3


def test_subtopic_runner_exits_promptly_on_cancel_without_waiting_for_slow_sibling() -> None:
    repo = SqlResearchRepository(SqliteExecutor(":memory:"))
    repo.initialize_schema()
    job = repo.create_job(ResearchRequest(topic="Schneller Abbruch", depth=ResearchDepth.FAST))
    repo.claim_job(job.id, worker_id="w-cancel")
    plan = ResearchPlan(
        normalized_title="Abbruch Plan",
        objective_summary="Zwei parallele Teilthemen",
        subtopics=[
            SubTopicPlan(index=1, title="Schnell-Abbruch", guiding_question="Q1"),
            SubTopicPlan(index=2, title="Langsamer Nachbar", guiding_question="Q2"),
        ],
    )
    profile = DepthProfile(depth=ResearchDepth.FAST, label="Fast", subtopic_count=2, parallel_subtopics=2)

    class _CancelVsSlowGateway:
        def generate_grounded(
            self,
            prompt: str,
            system_instruction: str,
            *,
            prefer_maps: bool = False,
        ) -> GroundedGeneration:
            _ = (prompt, prefer_maps)
            if "Teilgebiet 1" in system_instruction:
                raise JobCancelledError("Abbruch in Teilgebiet 1")
            time.sleep(2.5)
            return GroundedGeneration(text="Spät", citations=[])

    t0 = time.monotonic()
    with pytest.raises(JobCancelledError):
        execute_subtopics_batch(
            repository=repo,
            gateway=_CancelVsSlowGateway(),  # type: ignore[arg-type]
            job=job,
            plan=plan,
            profile=profile,
            existing_findings=[],
            check_alive=lambda: None,
        )
    elapsed = time.monotonic() - t0
    assert elapsed < 1.0
    repo.close()


def test_orchestrator_background_watcher_detects_db_cancellation_and_fires_remote_hook(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("src.research.orchestrator.CANCEL_WATCH_INTERVAL_SECONDS", 0.03)
    repo = SqlResearchRepository(SqliteExecutor(":memory:"))
    repo.initialize_schema()
    job = repo.create_job(ResearchRequest(topic="Watcher Test", depth=ResearchDepth.FAST))
    remote_cancelled: list[str] = []
    watcher_triggered = threading.Event()

    class _BlockingPlanLLM:
        def generate_structured(self, prompt: str, system_instruction: str, schema_cls: Any) -> Any:
            _ = (prompt, system_instruction, schema_cls)
            repo.request_cancellation(job.id)
            watcher_triggered.wait(timeout=1.5)
            raise JobCancelledError("Abbruch bemerkt")

        def generate_grounded(self, prompt: str, system_instruction: str, *, prefer_maps: bool = False) -> GroundedGeneration:
            _ = (prompt, system_instruction, prefer_maps)
            return GroundedGeneration(text="OK", citations=[])

    def _on_remote(jid: str) -> None:
        remote_cancelled.append(jid)
        watcher_triggered.set()

    orchestrator = ResearchOrchestrator(
        AppSettings(),
        repo,
        _BlockingPlanLLM(),
        on_remote_cancel=_on_remote,
    )
    res = orchestrator.execute_job(job.id, worker_id="gh-run-12345")
    assert res is None
    assert remote_cancelled == [job.id]
    final_job = repo.get_job(job.id)
    assert final_job is not None
    assert final_job.status == JobStatus.CANCELLED
    repo.close()


def test_cli_worker_skips_cancelled_job_without_connecting_ai_brain(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_file = tmp_path / "cli_cancel_skip.db"
    settings = AppSettings(sqlite_path=str(db_file))
    repo = SqlResearchRepository(SqliteExecutor(str(db_file)))
    repo.initialize_schema()
    job = repo.create_job(ResearchRequest(topic="Bereits gestoppt", depth=ResearchDepth.DEEP))
    repo.request_cancellation(job.id)
    repo.close()

    gateway_called = {"count": 0}

    def _fail_if_called() -> Any:
        gateway_called["count"] += 1
        raise AssertionError("create_research_gateway darf bei abgebrochenem Job nicht laufen")

    monkeypatch.setattr("src.worker.cli_worker.load_app_settings", lambda: settings)
    monkeypatch.setattr("src.worker.cli_worker.is_ai_brain_configured", lambda: True)
    monkeypatch.setattr("src.worker.cli_worker.create_research_gateway", _fail_if_called)

    exit_code = run_worker_cli(["--job-id", job.id])
    assert exit_code == 0
    assert gateway_called["count"] == 0
