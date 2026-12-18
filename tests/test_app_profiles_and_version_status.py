"""Tests for ai_brain v0.45+ app/task profiles, source_scope forwarding, and live version status."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from ai_brain import (
    AppProfileSpec,
    BrainCitation,
    BrainFetchedPage,
    BrainGenerationResult,
    BrainSearchResult,
    BrainStructuredResult,
    BrainTier,
    BrainVersionStatus,
    ExecutionMode,
    PaidSearchMode,
    ScrapeMode,
)
from pydantic import BaseModel
from src.__version__ import __version__
from src.config.domain_loader import load_default_domain_config
from src.config.settings import AppSettings
from src.domain.benchmark_models import BenchmarkRun, BenchmarkVerdict, ModeEvaluationItem
from src.domain.enums import ResearchDepth
from src.domain.models import ResearchReport, ResearchRequest, SourceCitation, SubTopicPlan
from src.research import brain_client
from src.research.brain_client import (
    RESEARCH_BOT_PROFILE,
    AiBrainVersionDisplay,
    fetch_ai_brain_version_display,
    get_cached_ai_brain_version_display,
    register_research_bot_profile,
    reset_profile_registration_cache,
)
from src.research.brain_gateway import BrainResearchGateway
from src.research.mode_comparator import build_comparison_summary, evaluate_benchmark_with_ai_brain
from src.research.orchestrator import ResearchOrchestrator
from src.storage.executor import SqliteExecutor
from src.storage.repository import SqlResearchRepository
from streamlit.testing.v1 import AppTest


class _SampleSchema(BaseModel):
    title: str
    score: int


class _ProfileAwareFakeBrain:
    """Fake AI-Brain v0.45+ supporting register_app_profile, get_version_status, task, and source_scope."""

    def __init__(
        self,
        *,
        version_status: BrainVersionStatus | None = None,
        subtopic_scopes: list[str] | None = None,
        enrichment_queries: list[str] | None = None,
        fail_ask: bool = False,
    ) -> None:
        self.registered_profiles: list[AppProfileSpec] = []
        self.version_status = version_status or BrainVersionStatus(
            installed_version="0.45.1",
            latest_version="0.45.1",
            is_up_to_date=True,
            status="Up to date",
            summary="AI-Brain v0.45.1 (Up to date)",
        )
        self.subtopic_scopes = subtopic_scopes or ["tech", "academic"]
        self.enrichment_queries = enrichment_queries if enrichment_queries is not None else []
        self.fail_ask = fail_ask
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.closed = False

    def register_app_profile(self, profile: AppProfileSpec) -> AppProfileSpec:
        self.registered_profiles.append(profile)
        self.calls.append(("register_app_profile", {"app_id": profile.app_id}))
        return profile

    def get_version_status(self) -> BrainVersionStatus:
        self.calls.append(("get_version_status", {}))
        return self.version_status

    def search(
        self,
        query: str,
        *,
        tier: BrainTier | str = BrainTier.FREE,
        language: str = "de",
        max_results: int = 8,
        use_maps: bool | None = None,
        task: str | None = None,
        source_scope: str | None = None,
        on_action: Any = None,
        cancel_check: Any = None,
    ) -> BrainSearchResult:
        _ = (on_action, cancel_check)
        self.calls.append(
            (
                "search",
                {
                    "query": query,
                    "tier": str(tier),
                    "language": language,
                    "max_results": max_results,
                    "use_maps": use_maps,
                    "task": task,
                    "source_scope": source_scope,
                },
            )
        )
        return BrainSearchResult(
            query=query,
            tier=BrainTier(str(tier)),
            citations=[
                BrainCitation(
                    url="https://restaurantguru.de/sample-detail",
                    title="Sample Detail",
                    snippet="4,7 ★ (120 Bewertungen), 15 €",
                )
            ],
            tools_executed=["yahoo_search"],
        )

    def fetch_page(self, url: str, *, cancel_check: Any = None) -> BrainFetchedPage:
        _ = cancel_check
        self.calls.append(("fetch_page", {"url": url}))
        return BrainFetchedPage(
            url=url,
            title="Detail",
            text_content="4,7 ★ (120 Bewertungen), 15 €",
            extractor_used="direct_http_fetch",
        )

    def generate_text(
        self,
        prompt: str,
        *,
        tier: BrainTier | str = BrainTier.FREE,
        system_instruction: str = "",
        task: str | None = None,
        on_action: Any = None,
        cancel_check: Any = None,
    ) -> BrainGenerationResult:
        _ = (system_instruction, on_action, cancel_check)
        self.calls.append(
            (
                "generate_text",
                {
                    "prompt": prompt,
                    "tier": str(tier),
                    "task": task,
                },
            )
        )
        return BrainGenerationResult(
            text="Synthesized text output with [Source](https://example.org/t).",
            tier=BrainTier(str(tier)),
            model_used="test-model",
            citations=[BrainCitation(url="https://example.org/t", title="Source", snippet="Fact")],
        )

    def generate_structured_with_details(
        self,
        prompt: str,
        schema_cls: type[BaseModel],
        *,
        tier: BrainTier | str = BrainTier.FREE,
        system_instruction: str = "",
        task: str | None = None,
        cancel_check: Any = None,
    ) -> BrainStructuredResult[Any]:
        _ = (system_instruction, cancel_check)
        self.calls.append(
            (
                "generate_structured_with_details",
                {
                    "prompt": prompt,
                    "schema": schema_cls.__name__,
                    "tier": str(tier),
                    "task": task,
                },
            )
        )
        fields = schema_cls.model_fields
        if "subtopics" in fields:
            subtopics = [
                {
                    "title": f"Subtopic {idx}",
                    "guiding_question": f"Question {idx}?",
                    "search_queries": [f"query {idx}"],
                    "source_scope": scope,
                }
                for idx, scope in enumerate(self.subtopic_scopes, start=1)
            ]
            parsed = schema_cls.model_validate(
                {
                    "normalized_title": "Plan Title",
                    "objective_summary": "Summary",
                    "subtopics": subtopics,
                }
            )
        elif "enrichment_queries" in fields:
            parsed = schema_cls.model_validate(
                {
                    "missing_details_summary": "Missing details",
                    "enrichment_queries": list(self.enrichment_queries),
                }
            )
        elif "body_markdown" in fields:
            parsed = schema_cls.model_validate(
                {
                    "report_title": "Final Report",
                    "executive_summary": "Concise executive summary.",
                    "key_takeaways": ["Takeaway 1"],
                    "body_markdown": "- Fact from [Source](https://example.org/a).",
                }
            )
        elif "recommended_mode" in fields:
            verdict = BenchmarkVerdict(
                headline="Paid is richer, Free is $0.",
                recommended_mode="paid",
                executive_comparison="Paid covers more sources.",
                key_differences=["Paid has more details"],
                mode_evaluations=[
                    ModeEvaluationItem(
                        depth="free",
                        score=7,
                        strengths=["Free"],
                        weaknesses=["Shorter"],
                        best_use_case="Quick check",
                    ),
                    ModeEvaluationItem(
                        depth="paid",
                        score=9,
                        strengths=["Detailed"],
                        weaknesses=["Costs budget"],
                        best_use_case="Deep review",
                    ),
                ],
            )
            parsed = schema_cls.model_validate(verdict.model_dump())
        else:
            parsed = schema_cls.model_validate({"title": "Ok", "score": 1})

        return BrainStructuredResult(
            parsed=parsed,
            model_used="test-struct-model",
            tier=BrainTier(str(tier)),
        )

    def ask(
        self,
        query: str,
        *,
        tier: BrainTier | str = BrainTier.FREE,
        language: str = "de",
        system_instruction: str = "",
        use_maps: bool | None = None,
        task: str | None = None,
        source_scope: str | None = None,
        on_action: Any = None,
        cancel_check: Any = None,
    ) -> BrainGenerationResult:
        _ = (system_instruction, on_action, cancel_check)
        self.calls.append(
            (
                "ask",
                {
                    "query": query,
                    "tier": str(tier),
                    "language": language,
                    "use_maps": use_maps,
                    "task": task,
                    "source_scope": source_scope,
                },
            )
        )
        if self.fail_ask:
            raise RuntimeError("ask unavailable")
        return BrainGenerationResult(
            text="- Verified finding ([Source](https://example.org/a)).",
            tier=BrainTier(str(tier)),
            model_used="test-ask-model",
            citations=[BrainCitation(url="https://example.org/a", title="Source A", snippet="S")],
        )

    def close(self) -> None:
        self.closed = True


class _OldSignatureBrain:
    """Legacy ai_brain double (< 0.45.0) without register_app_profile, get_version_status, task, or source_scope."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def generate_text(
        self,
        prompt: str,
        *,
        tier: BrainTier | str = BrainTier.FREE,
        system_instruction: str = "",
        on_action: Any = None,
    ) -> BrainGenerationResult:
        _ = on_action
        self.calls.append(("generate_text", {"prompt": prompt, "tier": str(tier), "system_instruction": system_instruction}))
        return BrainGenerationResult(text="Legacy text", tier=BrainTier.FREE, model_used="legacy-text")

    def generate_structured(
        self,
        prompt: str,
        schema_cls: type[BaseModel],
        *,
        tier: BrainTier | str = BrainTier.FREE,
        system_instruction: str = "",
    ) -> tuple[BaseModel, str]:
        self.calls.append(("generate_structured", {"prompt": prompt, "tier": str(tier), "system_instruction": system_instruction}))
        return schema_cls.model_validate({"title": "Legacy", "score": 88}), "legacy-struct"

    def ask(
        self,
        query: str,
        *,
        tier: BrainTier | str = BrainTier.FREE,
        language: str = "de",
        system_instruction: str = "",
        use_maps: bool | None = None,
        on_action: Any = None,
    ) -> BrainGenerationResult:
        _ = on_action
        self.calls.append(("ask", {"query": query, "tier": str(tier), "language": language, "use_maps": use_maps}))
        return BrainGenerationResult(text="Legacy ask", tier=BrainTier.FREE, model_used="legacy-ask")

    def search(
        self,
        query: str,
        *,
        tier: BrainTier | str = BrainTier.FREE,
        language: str = "de",
        max_results: int = 8,
        use_maps: bool | None = None,
        on_action: Any = None,
    ) -> BrainSearchResult:
        _ = on_action
        self.calls.append(("search", {"query": query, "tier": str(tier), "language": language, "max_results": max_results, "use_maps": use_maps}))
        return BrainSearchResult(query=query, tier=BrainTier.FREE, citations=[], tools_executed=[])


class TestResearchBotProfileAndRegistration:
    def test_profile_definition_matches_required_tasks_and_presets(self) -> None:
        assert RESEARCH_BOT_PROFILE is not None
        assert RESEARCH_BOT_PROFILE.app_id == "research-bot"
        assert RESEARCH_BOT_PROFILE.display_name == "Research-Bot"
        assert RESEARCH_BOT_PROFILE.icon == "🔬"
        assert RESEARCH_BOT_PROFILE.app_version == __version__
        assert [t.task_id for t in RESEARCH_BOT_PROFILE.tasks] == [
            "plan",
            "search",
            "investigate",
            "synthesize",
        ]

        plan_task = RESEARCH_BOT_PROFILE.get_task("plan")
        assert plan_task is not None
        assert plan_task.is_structured is True
        assert plan_task.paid_execution_mode == ExecutionMode.SINGLE
        assert plan_task.thinking_level == "low"
        assert plan_task.paid_thinking_level == "medium"

        search_task = RESEARCH_BOT_PROFILE.get_task("search")
        assert search_task is not None
        assert search_task.search.enabled is True
        assert search_task.search.max_search_tools == 3
        assert search_task.search.early_stop_min_hits == 4
        assert search_task.search.allow_trailing_tools is False
        assert search_task.search.paid_search == PaidSearchMode.ON
        assert search_task.search.paid_max_search_tools == 4
        assert search_task.search.paid_early_stop_min_hits == 0

        investigate_task = RESEARCH_BOT_PROFILE.get_task("investigate")
        assert investigate_task is not None
        assert investigate_task.paid_execution_mode == ExecutionMode.SINGLE
        assert investigate_task.thinking_level == "medium"
        assert investigate_task.paid_thinking_level == "high"
        assert investigate_task.search.enabled is True
        assert investigate_task.search.max_search_tools == 3
        assert investigate_task.search.early_stop_min_hits == 4
        assert investigate_task.search.scrape_mode == ScrapeMode.ON_DEMAND
        assert investigate_task.search.max_pages_to_scrape == 1
        assert investigate_task.search.paid_search == PaidSearchMode.ON
        assert investigate_task.search.paid_max_search_tools == 4
        assert investigate_task.search.paid_early_stop_min_hits == 0
        assert investigate_task.search.paid_scrape_mode == ScrapeMode.ALWAYS
        assert investigate_task.search.paid_max_pages_to_scrape == 3

        synth_task = RESEARCH_BOT_PROFILE.get_task("synthesize")
        assert synth_task is not None
        assert synth_task.is_structured is True
        assert synth_task.paid_execution_mode == ExecutionMode.DUAL_MERGE
        assert synth_task.paid_thinking_level == "high"

    def test_profile_registration_is_idempotent_and_handles_legacy_or_errors(self) -> None:
        reset_profile_registration_cache()
        brain = _ProfileAwareFakeBrain()

        gw1 = BrainResearchGateway(brain=brain, tier="free")
        gw1_child = gw1.for_job(tier="paid")
        gw2 = BrainResearchGateway(brain=brain, tier="paid")
        _ = (gw1_child, gw2)

        assert len(brain.registered_profiles) == 1
        assert brain.registered_profiles[0].app_id == "research-bot"

        reset_profile_registration_cache()
        with patch("ai_brain.connect", return_value=brain) as mock_connect:
            connected = brain_client.connect_ai_brain()
            assert connected is brain
            mock_connect.assert_called_once_with(caller="Research-Bot")
            assert len(brain.registered_profiles) == 2

        reset_profile_registration_cache()
        assert register_research_bot_profile(_OldSignatureBrain()) is False

        with patch.object(brain_client, "RESEARCH_BOT_PROFILE", None):
            assert register_research_bot_profile(brain, force=True) is False

        class _FailingRegisterBrain(_ProfileAwareFakeBrain):
            def __init__(self) -> None:
                super().__init__()
                self.attempts = 0

            def register_app_profile(self, profile: AppProfileSpec) -> AppProfileSpec:
                self.attempts += 1
                if self.attempts == 1:
                    raise RuntimeError("transient db error")
                return super().register_app_profile(profile)

        reset_profile_registration_cache()
        flaky = _FailingRegisterBrain()
        assert register_research_bot_profile(flaky) is False
        assert register_research_bot_profile(flaky) is True
        assert flaky.attempts == 2


class TestSourceScopeAndTaskForwarding:
    def test_subtopic_plan_source_scope_backwards_compatibility(self) -> None:
        legacy_plan = SubTopicPlan.model_validate(
            {
                "index": 1,
                "title": "Legacy",
                "guiding_question": "What?",
                "search_queries": ["legacy query"],
            }
        )
        assert legacy_plan.source_scope == "general"

        upper_plan = SubTopicPlan.model_validate(
            {
                "index": 2,
                "title": "Tech",
                "guiding_question": "How?",
                "search_queries": ["tech query"],
                "source_scope": " TECH ",
            }
        )
        assert upper_plan.source_scope == "tech"

        unknown_plan = SubTopicPlan.model_validate(
            {
                "index": 3,
                "title": "Invalid",
                "guiding_question": "Why?",
                "search_queries": ["q"],
                "source_scope": "sports",
            }
        )
        assert unknown_plan.source_scope == "general"

    def test_end_to_end_task_and_source_scope_forwarding_in_pipeline_and_comparator(self) -> None:
        reset_profile_registration_cache()
        repo = SqlResearchRepository(SqliteExecutor(":memory:"))
        repo.initialize_schema()

        cfg = load_default_domain_config()
        paid_profile = cfg.depth_profiles[ResearchDepth.PAID].model_copy(
            update={"enable_deep_baseline": True}
        )
        updated_cfg = cfg.model_copy(
            update={
                "depth_profiles": {
                    **cfg.depth_profiles,
                    ResearchDepth.PAID: paid_profile,
                }
            }
        )
        repo.save_domain_config(updated_cfg)

        tech_job = repo.create_job(
            ResearchRequest(topic="Rust async runtimes benchmark 2026", depth=ResearchDepth.PAID)
        )
        brain = _ProfileAwareFakeBrain(
            subtopic_scopes=["tech", "academic", "news"],
            enrichment_queries=["tokio rust benchmark 2026"],
        )
        gw = BrainResearchGateway(brain=brain)
        report = ResearchOrchestrator(AppSettings(), repo, gw).execute_job(tech_job.id, worker_id="w1")
        assert report is not None

        struct_calls = [k for n, k in brain.calls if n == "generate_structured_with_details"]
        assert [c["task"] for c in struct_calls] == ["plan", "plan", "synthesize"]

        ask_calls = [k for n, k in brain.calls if n == "ask"]
        assert all(c["task"] == "investigate" for c in ask_calls)
        # Baseline call + 3 subtopic calls (order of subtopics is parallel, so compare sets)
        assert ask_calls[0]["source_scope"] == "general"
        assert {c["source_scope"] for c in ask_calls[1:]} == {"tech", "academic", "news"}

        search_calls = [k for n, k in brain.calls if n == "search"]
        assert len(search_calls) == 1
        assert search_calls[0]["task"] == "search"
        assert search_calls[0]["source_scope"] == "general"

        text_calls = [k for n, k in brain.calls if n == "generate_text"]
        assert len(text_calls) == 1
        assert text_calls[0]["task"] == "investigate"

        # Local topic overrides subtopic source_scope to "local" for baseline, investigate, and search
        local_job = repo.create_job(
            ResearchRequest(
                topic="Die besten Tapas Restaurants in Alicante",
                focus_instructions="mit Adresse und Bewertung",
                depth=ResearchDepth.PAID,
            )
        )
        brain.calls.clear()
        brain.enrichment_queries = ["El Portal Alicante Adresse"]
        local_report = ResearchOrchestrator(AppSettings(), repo, gw).execute_job(
            local_job.id, worker_id="w2"
        )
        assert local_report is not None
        local_asks = [k for n, k in brain.calls if n == "ask"]
        assert all(c["task"] == "investigate" and c["source_scope"] == "local" for c in local_asks)
        local_searches = [k for n, k in brain.calls if n == "search"]
        assert local_searches[0]["task"] == "search"
        assert local_searches[0]["source_scope"] == "local"

        # Benchmark evaluation uses task="plan"
        brain.calls.clear()
        run = BenchmarkRun(
            id="run-1",
            topic="Rust async",
            focus_instructions="",
            report_format="compact",
            language="de",
            free_job_id="j-free",
            paid_job_id="j-paid",
        )
        rep_free = ResearchReport(
            job_id="j-free",
            title="Free",
            topic="Rust async",
            depth=ResearchDepth.FREE,
            language="de",
            executive_summary="Summary",
            content_markdown="## Inhalt\nFree",
            citations=[SourceCitation(url="https://example.org/1", title="S1")],
            duration_seconds=10,
        )
        rep_paid = rep_free.model_copy(update={"job_id": "j-paid", "depth": ResearchDepth.PAID})
        summary = build_comparison_summary(
            {ResearchDepth.FREE: None, ResearchDepth.PAID: None},
            {ResearchDepth.FREE: rep_free, ResearchDepth.PAID: rep_paid},
        )
        verdict = evaluate_benchmark_with_ai_brain(
            run,
            {ResearchDepth.FREE: rep_free, ResearchDepth.PAID: rep_paid},
            summary,
            gateway=gw,
        )
        assert verdict.recommended_mode == "paid"
        comp_calls = [k for n, k in brain.calls if n == "generate_structured_with_details"]
        assert comp_calls[-1]["task"] == "plan"

        repo.close()

    def test_grounded_fallback_and_legacy_brain_strip_unsupported_kwargs(self) -> None:
        reset_profile_registration_cache()
        old_brain = _OldSignatureBrain()
        legacy_gw = BrainResearchGateway(brain=old_brain, tier="free")

        assert legacy_gw.generate_text("P", "S", task="investigate").text == "Legacy text"
        assert legacy_gw.generate_structured("P", "S", _SampleSchema, task="plan").title == "Legacy"
        assert (
            legacy_gw.generate_grounded(
                "Q", "S", prefer_maps=True, task="investigate", source_scope="local"
            ).text
            == "Legacy ask"
        )
        assert legacy_gw.search_web("Q", task="search", source_scope="news") == []
        assert all("task" not in k and "source_scope" not in k for _, k in old_brain.calls)

        # Fallback from ask() -> generate_text() preserves task
        failing_brain = _ProfileAwareFakeBrain(fail_ask=True)
        gw = BrainResearchGateway(brain=failing_brain, tier="free")
        res = gw.generate_grounded("Q", "S", task="investigate", source_scope="tech")
        assert "Synthesized text output" in res.text
        text_calls = [k for n, k in failing_brain.calls if n == "generate_text"]
        assert text_calls[-1]["task"] == "investigate"

    def test_generate_structured_forwards_on_action_when_supported_and_skips_legacy(self) -> None:
        reset_profile_registration_cache()
        emitted: list[str] = []

        class _ActionStructBrain(_ProfileAwareFakeBrain):
            def generate_structured_with_details(
                self,
                prompt: str,
                schema_cls: type[BaseModel],
                *,
                tier: BrainTier | str = BrainTier.FREE,
                system_instruction: str = "",
                task: str | None = None,
                on_action: Any = None,
                cancel_check: Any = None,
            ) -> BrainStructuredResult[Any]:
                if callable(on_action):
                    on_action("Merge via test-model...")
                return super().generate_structured_with_details(
                    prompt,
                    schema_cls,
                    tier=tier,
                    system_instruction=system_instruction,
                    task=task,
                    cancel_check=cancel_check,
                )

        gw = BrainResearchGateway(brain=_ActionStructBrain(), tier="paid", on_action=emitted.append)
        parsed = gw.generate_structured("Prompt", "System", _SampleSchema, task="synthesize")
        assert parsed.title == "Ok"
        assert any("Merge via test-model..." in msg for msg in emitted)

        old_brain = _OldSignatureBrain()
        legacy_emitted: list[str] = []
        legacy_gw = BrainResearchGateway(brain=old_brain, tier="free", on_action=legacy_emitted.append)
        assert legacy_gw.generate_structured("Prompt", "System", _SampleSchema, task="plan").title == "Legacy"
        assert all("on_action" not in k for _, k in old_brain.calls)

    def test_orchestrator_measures_full_synthesis_duration_and_includes_synthesis_warnings(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from datetime import UTC, datetime, timedelta

        reset_profile_registration_cache()
        db_file = tmp_path / "orch_duration.db"
        repo = SqlResearchRepository(SqliteExecutor(str(db_file)))
        repo.initialize_schema()

        base_now = datetime.now(UTC)
        clock = {"now": base_now}

        class _FakeDatetime:
            @classmethod
            def now(cls, tz: Any = None) -> datetime:
                return clock["now"] if tz is not None else clock["now"].replace(tzinfo=None)

            @classmethod
            def fromisoformat(cls, value: str) -> datetime:
                return datetime.fromisoformat(value)

        class _SlowSynthBrain(_ProfileAwareFakeBrain):
            def generate_structured_with_details(
                self,
                prompt: str,
                schema_cls: type[BaseModel],
                *,
                tier: BrainTier | str = BrainTier.FREE,
                system_instruction: str = "",
                task: str | None = None,
                on_action: Any = None,
                cancel_check: Any = None,
            ) -> BrainStructuredResult[Any]:
                _ = on_action
                res = super().generate_structured_with_details(
                    prompt,
                    schema_cls,
                    tier=tier,
                    system_instruction=system_instruction,
                    task=task,
                    cancel_check=cancel_check,
                )
                if "body_markdown" in schema_cls.model_fields:
                    clock["now"] = clock["now"] + timedelta(seconds=320)
                    return res.model_copy(update={"warnings": ["Slot 1: Zeitlimit nach Slot 2 überschritten"]})
                clock["now"] = clock["now"] + timedelta(seconds=10)
                return res

        monkeypatch.setattr("src.research.orchestrator.datetime", _FakeDatetime)
        job = repo.create_job(ResearchRequest(topic="Test Dauer Synthese", depth=ResearchDepth.PAID))
        gw = BrainResearchGateway(brain=_SlowSynthBrain())
        report = ResearchOrchestrator(AppSettings(), repo, gw).execute_job(job.id, worker_id="w-dur")
        repo.close()

        assert report is not None
        assert report.duration_seconds >= 320
        assert "Slot 1: Zeitlimit nach Slot 2 überschritten" in report.content_markdown


class TestLiveVersionStatusAndSidebarUI:
    def test_fetch_version_status_up_to_date_outdated_and_fallbacks(self) -> None:
        up_to_date_brain = _ProfileAwareFakeBrain(
            version_status=BrainVersionStatus(
                installed_version="0.45.1",
                latest_version="0.45.1",
                is_up_to_date=True,
                status="Up to date",
                summary="AI-Brain v0.45.1 (Up to date)",
            )
        )
        with (
            patch("src.research.brain_client.is_ai_brain_configured", return_value=True),
            patch("src.research.brain_client.get_installed_ai_brain_version", return_value="0.45.1"),
            patch("src.research.brain_client.connect_ai_brain", return_value=up_to_date_brain),
        ):
            display = fetch_ai_brain_version_display()
            assert "Up to date" in display.caption
            assert "0.45.1" in display.caption
            assert display.warning is None
            assert up_to_date_brain.closed is True

        outdated_brain = _ProfileAwareFakeBrain(
            version_status=BrainVersionStatus(
                installed_version="0.45.0",
                latest_version="0.46.0",
                is_up_to_date=False,
                status="Update available",
                summary="AI-Brain v0.45.0 (latest: v0.46.0)",
            )
        )
        with (
            patch("src.research.brain_client.is_ai_brain_configured", return_value=True),
            patch("src.research.brain_client.get_installed_ai_brain_version", return_value="0.45.0"),
            patch("src.research.brain_client.connect_ai_brain", return_value=outdated_brain),
        ):
            stale_display = fetch_ai_brain_version_display()
            assert "Update available" in stale_display.caption
            assert "v0.46.0" in stale_display.caption
            assert stale_display.warning is not None
            assert "Manage app -> Reboot app" in stale_display.warning
            assert outdated_brain.closed is True

        # Missing AI_BRAIN_KEY skips connect_ai_brain and falls back cleanly
        with (
            patch("src.research.brain_client.is_ai_brain_configured", return_value=False),
            patch("src.research.brain_client.get_installed_ai_brain_version", return_value="0.44.1"),
            patch("src.research.brain_client.connect_ai_brain") as mock_connect,
        ):
            offline_display = fetch_ai_brain_version_display()
            mock_connect.assert_not_called()
            assert offline_display.caption == "AI-Brain `v0.44.1`"
            assert offline_display.warning is None

        # Legacy ai_brain without get_version_status falls back cleanly
        with (
            patch("src.research.brain_client.is_ai_brain_configured", return_value=True),
            patch("src.research.brain_client.get_installed_ai_brain_version", return_value="0.44.1"),
            patch("src.research.brain_client.connect_ai_brain", return_value=_OldSignatureBrain()),
        ):
            legacy_display = fetch_ai_brain_version_display()
            assert legacy_display.caption == "AI-Brain `v0.44.1`"
            assert legacy_display.warning is None

    def test_version_status_session_cache_respects_300s_ttl(self) -> None:
        state: dict[str, Any] = {}
        first = AiBrainVersionDisplay(caption="AI-Brain `v0.45.1` · Up to date", status="Up to date")
        second = AiBrainVersionDisplay(
            caption="AI-Brain `v0.45.1` · Update available (`v0.46.0`)",
            warning="Outdated AI-Brain. Please run **Manage app -> Reboot app** in Streamlit Cloud.",
            status="Update available",
        )
        with patch(
            "src.research.brain_client.fetch_ai_brain_version_display",
            side_effect=[first, second],
        ) as mock_fetch:
            res1 = get_cached_ai_brain_version_display(state, now_monotonic=100.0)
            res2 = get_cached_ai_brain_version_display(state, now_monotonic=350.0)
            res3 = get_cached_ai_brain_version_display(state, now_monotonic=401.0)

        assert mock_fetch.call_count == 2
        assert res1 == first
        assert res2 == first
        assert res3 == second

    def test_sidebar_renders_up_to_date_and_outdated_reboot_warning(self, tmp_path: Path) -> None:
        db_file = tmp_path / "ui_version_status.db"
        settings = AppSettings(sqlite_path=str(db_file), app_password="")
        repo = SqlResearchRepository(SqliteExecutor(str(db_file)))
        repo.initialize_schema()

        def _entry() -> None:
            from src.ui.app import run_streamlit_app as _run

            _run()

        up_to_date = AiBrainVersionDisplay(
            caption="AI-Brain `v0.45.1` · Up to date",
            warning=None,
            installed_version="0.45.1",
            latest_version="0.45.1",
            status="Up to date",
        )
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("src.ui.app.load_app_settings", lambda: settings)
            mp.setattr("src.ui.app.get_cached_ai_brain_version_display", lambda *_a, **_kw: up_to_date)
            mp.setattr("src.ui.views.new_research_view.is_ai_brain_configured", lambda: True)
            mp.setattr("src.ui.views.active_jobs_view.JobDispatcher.auto_recover_stale_jobs", lambda *_a, **_kw: 0)

            at_ok = AppTest.from_function(_entry).run()
            assert not at_ok.exception
            assert any("Up to date" in c.value for c in at_ok.sidebar.caption)
            assert not list(at_ok.sidebar.warning)

        outdated = AiBrainVersionDisplay(
            caption="AI-Brain `v0.45.0` · Update available (`v0.45.1`)",
            warning=(
                "Outdated AI-Brain (`v0.45.0` instead of `v0.45.1`). "
                "Please run **Manage app -> Reboot app** in Streamlit Cloud."
            ),
            installed_version="0.45.0",
            latest_version="0.45.1",
            status="Update available",
        )
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("src.ui.app.load_app_settings", lambda: settings)
            mp.setattr("src.ui.app.get_cached_ai_brain_version_display", lambda *_a, **_kw: outdated)
            mp.setattr("src.ui.views.new_research_view.is_ai_brain_configured", lambda: True)
            mp.setattr("src.ui.views.active_jobs_view.JobDispatcher.auto_recover_stale_jobs", lambda *_a, **_kw: 0)

            at_stale = AppTest.from_function(_entry).run()
            assert not at_stale.exception
            assert any("Update available" in c.value for c in at_stale.sidebar.caption)
            assert any("Manage app -> Reboot app" in w.value for w in at_stale.sidebar.warning)

        repo.close()
