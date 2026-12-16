"""Tests für Single-Pass-Orchestrator (Resume, Abbruch), Briefing, Quellenprüfung, E-Mail & Worker."""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar
from unittest.mock import MagicMock

import pytest
from pydantic import BaseModel
from src.config.domain_loader import load_default_domain_config
from src.config.settings import AppSettings
from src.domain.enums import JobStatus, ResearchDepth, WorkerMode
from src.domain.exceptions import LLMProviderError
from src.domain.models import (
    ResearchJob,
    ResearchPlan,
    ResearchReport,
    ResearchRequest,
    SourceCitation,
    SubTopicFinding,
    SubTopicPlan,
)
from src.notifications.email_renderer import (
    build_report_app_url,
    format_duration_human,
    render_report_email_html,
)
from src.notifications.notifier import mask_email_for_log
from src.research.brain_gateway import GroundedGeneration
from src.research.orchestrator import ResearchOrchestrator
from src.research.report_formatter import assemble_report_markdown, build_research_briefing_block
from src.research.result_verifier import (
    analyze_source_diversity,
    build_verification_markdown_section,
)
from src.storage.executor import SqliteExecutor
from src.storage.repository import SqlResearchRepository
from src.worker.dispatcher import JobDispatcher, resolve_effective_worker_mode
from src.worker.github_dispatcher import GitHubActionsDispatcher

ModelT = TypeVar("ModelT", bound=BaseModel)


class FakeLLMGateway:
    """Deterministisches Fake-LLM ohne echte API-Calls für schnelle, isolierte Tests."""

    def __init__(self, on_step_hook: Callable[[], None] | None = None) -> None:
        self.grounded_calls = 0
        self.structured_calls = 0
        self._hook = on_step_hook

    def generate_structured(
        self,
        prompt: str,
        system_instruction: str,
        schema_cls: type[ModelT],
    ) -> ModelT:
        _ = (prompt, system_instruction)
        self.structured_calls += 1
        if self._hook:
            self._hook()

        fields = schema_cls.model_fields
        if "subtopics" in fields:
            return schema_cls.model_validate(
                {
                    "normalized_title": "Analyse: Festkörperbatterien 2026",
                    "objective_summary": "Untersuchung von Energiedichte und Serienreife.",
                    "subtopics": [
                        {
                            "title": "Zellchemie",
                            "guiding_question": "Welche Elektrolyte dominieren?",
                            "search_queries": ["solid state electrolyte 2026"],
                        },
                        {
                            "title": "Serienproduktion",
                            "guiding_question": "Wann startet die Massenfertigung?",
                            "search_queries": ["solid state battery mass production"],
                        },
                        {
                            "title": "Kostenstruktur",
                            "guiding_question": "Wie hoch sind die EUR/kWh?",
                            "search_queries": ["solid state kwh cost"],
                        },
                    ],
                }
            )
        if "enrichment_queries" in fields:
            return schema_cls.model_validate(
                {"missing_details_summary": "", "enrichment_queries": []}
            )
        return schema_cls.model_validate(
            {
                "report_title": "Gesamtdossier Festkörperbatterien",
                "executive_summary": "Festkörperzellen stehen vor dem industriellen Hochlauf.",
                "key_takeaways": ["450 Wh/kg erreicht", "Pilotlinien ab 2027"],
                "body_markdown": "",
            }
        )

    def generate_grounded(
        self,
        prompt: str,
        system_instruction: str,
        *,
        prefer_maps: bool = False,
    ) -> GroundedGeneration:
        _ = (prompt, system_instruction, prefer_maps)
        self.grounded_calls += 1
        if self._hook:
            self._hook()
        return GroundedGeneration(
            text="- Gefundene Fakten aus dem Web mit [Studie](https://example.com/study).",
            citations=[SourceCitation(url="https://example.com/study", title="Battery Paper")],
        )


class FakeNotifier:
    def __init__(self) -> None:
        self.notified_jobs: list[str] = []

    def notify_report_ready(self, job: ResearchJob, report: ResearchReport) -> bool:
        _ = report
        self.notified_jobs.append(job.id)
        return True


class TestOrchestratorAndCheckpoints:
    def test_full_pipeline_persists_report_and_triggers_email(self) -> None:
        repo = SqlResearchRepository(SqliteExecutor(":memory:"))
        repo.initialize_schema()
        settings = AppSettings(email_to="empfaenger@domain.de")
        llm = FakeLLMGateway()
        notifier = FakeNotifier()

        job = repo.create_job(
            ResearchRequest(
                topic="Festkörperbatterien",
                depth=ResearchDepth.FREE,
                notify_email="empfaenger@domain.de",
            )
        )
        orchestrator = ResearchOrchestrator(settings, repo, llm, notifier)
        report = orchestrator.execute_job(job.id, worker_id="test-worker")

        assert report is not None
        assert "Gesamtdossier Festkörperbatterien" in report.title
        assert len(report.citations) == 1
        assert notifier.notified_jobs == [job.id]

        final_job = repo.get_job(job.id)
        assert final_job is not None
        assert final_job.status == JobStatus.COMPLETED
        assert final_job.email_sent is True
        repo.close()

    def test_resumes_from_checkpoint_skipping_completed_subtopics(self) -> None:
        repo = SqlResearchRepository(SqliteExecutor(":memory:"))
        repo.initialize_schema()
        llm = FakeLLMGateway()

        job = repo.create_job(ResearchRequest(topic="Marathon Thema", depth=ResearchDepth.FREE))
        plan = ResearchPlan(
            normalized_title="Marathon Plan",
            objective_summary="Drei Schritte",
            subtopics=[
                SubTopicPlan(index=1, title="T1", guiding_question="Q1"),
                SubTopicPlan(index=2, title="T2", guiding_question="Q2"),
                SubTopicPlan(index=3, title="T3", guiding_question="Q3"),
            ],
        )
        repo.save_plan_checkpoint(job.id, plan)
        repo.save_findings_checkpoint(
            job.id,
            [
                SubTopicFinding(subtopic_index=1, title="T1", analysis_markdown="A1"),
                SubTopicFinding(subtopic_index=2, title="T2", analysis_markdown="A2"),
            ],
        )

        report = ResearchOrchestrator(AppSettings(), repo, llm).execute_job(job.id, worker_id="resume-worker")
        assert report is not None
        assert llm.grounded_calls == 1
        assert "## 1. T1" in report.content_markdown
        assert "## 2. T2" in report.content_markdown
        assert "## 3. T3" in report.content_markdown
        repo.close()

    def test_cooperative_cancellation_stops_running_job_cleanly(self) -> None:
        repo = SqlResearchRepository(SqliteExecutor(":memory:"))
        repo.initialize_schema()
        job = repo.create_job(ResearchRequest(topic="Stopp Test", depth=ResearchDepth.FREE))

        llm = FakeLLMGateway(on_step_hook=lambda: repo.request_cancellation(job.id))
        result = ResearchOrchestrator(AppSettings(), repo, llm).execute_job(job.id, worker_id="cancel-worker")
        assert result is None
        updated = repo.get_job(job.id)
        assert updated is not None
        assert updated.status == JobStatus.CANCELLED
        repo.close()

    def test_orchestrator_auto_resumes_from_checkpoint_on_transient_503(self) -> None:
        repo = SqlResearchRepository(SqliteExecutor(":memory:"))
        repo.initialize_schema()
        job = repo.create_job(ResearchRequest(topic="Auto-Resume Badestellen", depth=ResearchDepth.FREE))

        flaky_state = {"failed_once": False}

        def _flaky_hook() -> None:
            if llm.grounded_calls == 2 and not flaky_state["failed_once"]:
                flaky_state["failed_once"] = True
                raise LLMProviderError("503 service_unavailable high demand")

        llm = FakeLLMGateway(on_step_hook=_flaky_hook)
        orchestrator = ResearchOrchestrator(AppSettings(), repo, llm)

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("src.research.orchestrator.FAST_RESUME_COOLDOWN_SECONDS", 0.01)
            report = orchestrator.execute_job(job.id, worker_id="self-healing-worker")

        assert flaky_state["failed_once"] is True
        assert report is not None
        final_job = repo.get_job(job.id)
        assert final_job is not None
        assert final_job.status == JobStatus.COMPLETED
        repo.close()


class TestFormattingVerificationEmailAndWorker:
    def test_briefing_block_and_source_diversity_verification(self) -> None:
        cfg = load_default_domain_config()
        job = ResearchJob(
            id="job_briefing_test",
            topic="Top 7 Badeseen in Bayern",
            focus_instructions="Nur sauberes Wasser & gute Erreichbarkeit mit der Bahn.",
        )
        plan = ResearchPlan(
            normalized_title="Badeseen in Bayern",
            objective_summary="Recherche zu bayerischen Badeseen.",
            subtopics=[
                SubTopicPlan(index=1, title="Wasserqualität", guiding_question="Welche Seen sind sauber?"),
            ],
        )
        citations = [
            SourceCitation(url="https://docs.python.org/3/library/asyncio.html", title="Python Docs"),
            SourceCitation(url="https://www.reddit.com/r/Python/123", title="Reddit Discussion"),
            SourceCitation(url="https://de.wikipedia.org/wiki/Python", title="Wikipedia: Python"),
        ]
        summary = analyze_source_diversity(citations)
        assert summary.total_sources == 3
        assert summary.distinct_domains_count == 3
        assert summary.community_sources_count == 1
        assert summary.academic_sources_count == 1

        verif_md = build_verification_markdown_section(citations, language="de")
        assert "## 🛡️ Quellenprüfung" in verif_md
        assert "3 unabhängigen Domains" in verif_md

        briefing = build_research_briefing_block(job.topic, job.focus_instructions, plan, language="de")
        assert "Top 7 Badeseen in Bayern" in briefing
        assert "Eingesetzte Recherche-Tools" not in briefing

        full_md = assemble_report_markdown(
            report_title="Badeseen in Bayern",
            body_markdown="Hauptbericht über Seen.",
            key_takeaways=["Königssee sauber"],
            plan=plan,
            findings=[],
            citations=citations,
            language="de",
            cfg=cfg,
            omit_wrapper_sections=False,
            job=job,
        )
        assert "## 🛡️ Quellenprüfung" in full_md
        assert "> [!NOTE] **Recherche-Auftrag & Suchkriterien:**" in full_md

    def test_email_renderer_escapes_injected_script_tags_and_masks_pii(self) -> None:
        report = ResearchReport(
            job_id="job42",
            title="Test <script>alert(1)</script>",
            topic="Sicherheit",
            depth=ResearchDepth.PAID,
            language="de",
            executive_summary="Kurzfassung",
            key_takeaways=["Fakt 1"],
            content_markdown="# Titel\n\n Böses <script>evil()</script> und [Link](javascript:alert(1)).",
            citations=[SourceCitation(url="https://example.com", title="Quelle")],
            duration_seconds=4500,
        )
        app_url = build_report_app_url("https://my-app.streamlit.app", "job42", "GeheimPW")
        html_mail = render_report_email_html(report, app_report_url=app_url)

        assert "<script>" not in html_mail
        assert "javascript:" not in html_mail
        assert "auth=ro%3A" in html_mail
        assert format_duration_human(4500) == "1 Std. 15 Min."
        assert mask_email_for_log("holger@beispiel.de") == "h***@beispiel.de"

    def test_worker_dispatch_modes_and_github_cancel_validation(self) -> None:
        local_only = AppSettings(
            worker_mode=WorkerMode.AUTO,
            github_token="ghp_valid",
            github_repo="hschenke/research-bot",
            turso_url="",
            turso_auth_token="",
        )
        assert resolve_effective_worker_mode(local_only) == WorkerMode.LOCAL

        cloud_settings = AppSettings(
            worker_mode=WorkerMode.AUTO,
            github_token="ghp_valid",
            github_repo="hschenke/research-bot",
            turso_url="libsql://research-bot.turso.io",
            turso_auth_token="ey_valid_token",
        )
        assert resolve_effective_worker_mode(cloud_settings) == WorkerMode.GITHUB

        dispatcher = JobDispatcher(cloud_settings)
        mock_runner = MagicMock()
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("src.worker.dispatcher.is_ai_brain_tier_compatible", lambda: True)
            mp.setattr("src.worker.dispatcher.get_shared_local_runner", lambda _s: mock_runner)
            label = dispatcher.dispatch("job_free_1", depth=ResearchDepth.FREE)
            assert "Turbo-Worker" in label
            mock_runner.submit_job.assert_called_once_with("job_free_1")

        mock_runner_stale = MagicMock()
        with pytest.MonkeyPatch.context() as mp:
            gh_trigger_mock = MagicMock()
            mp.setattr("src.worker.dispatcher.is_ai_brain_tier_compatible", lambda: False)
            mp.setattr("src.worker.dispatcher.get_shared_local_runner", lambda _s: mock_runner_stale)
            mp.setattr(GitHubActionsDispatcher, "trigger_workflow", gh_trigger_mock)
            stale_label = dispatcher.dispatch("job_free_stale", depth=ResearchDepth.FREE)
            assert "GitHub Actions" in stale_label
            gh_trigger_mock.assert_called_once_with("job_free_stale")
            mock_runner_stale.submit_job.assert_not_called()

        gh = GitHubActionsDispatcher(cloud_settings)
        assert gh.cancel_workflow_for_worker("local-thread") is False
        assert gh.cancel_workflow_for_worker("gh-run-not-a-number") is False

        ok_resp = MagicMock(status_code=202)
        with pytest.MonkeyPatch.context() as mp:
            post_mock = MagicMock(return_value=ok_resp)
            mp.setattr("requests.post", post_mock)
            assert gh.cancel_workflow_for_worker("gh-run-12345678") is True
            assert post_mock.call_args.args[0].endswith("/actions/runs/12345678/cancel")
