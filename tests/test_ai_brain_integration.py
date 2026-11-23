"""Tests für reine AI-Brain-Integration (Gateway, Single-Pass, Deep Boost, Worker & UI)."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from ai_brain import (
    AppBrainPolicy,
    BrainCitation,
    BrainGenerationResult,
    BrainTier,
)
from ai_brain.exceptions import BrainProviderError
from pydantic import BaseModel
from src.config.settings import AppSettings
from src.domain.enums import AuthRole, JobStatus, ResearchDepth
from src.domain.exceptions import InputValidationError, LLMProviderError
from src.domain.models import ResearchRequest
from src.research.brain_gateway import BrainResearchGateway, create_research_gateway
from src.research.orchestrator import ResearchOrchestrator
from src.security.sanitization import validate_brain_tier, validate_research_request
from src.storage.executor import SqliteExecutor
from src.storage.repository import SqlResearchRepository
from src.worker.cli_worker import run_worker_cli
from streamlit.testing.v1 import AppTest


class _SampleSchema(BaseModel):
    title: str
    score: int


class _FakeBrain:
    """Deterministisches AI-Brain-Double für schnelle, netzwerkfreie Tests."""

    def __init__(self, policy: AppBrainPolicy | None = None, subtopic_count: int = 2) -> None:
        self.policy = policy or AppBrainPolicy(
            llm_tier=BrainTier.DEEP,
            search_tier=BrainTier.STANDARD,
            maps_mode="auto",
            allow_paid=False,
        )
        self.subtopic_count = subtopic_count
        self.backend_name = "Turso Cloud (test-brain)"
        self.closed = False
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.saved_policies: list[AppBrainPolicy] = []

    def get_app_policy(self) -> AppBrainPolicy:
        self.calls.append(("get_app_policy", {}))
        return self.policy

    def set_app_policy(self, policy: AppBrainPolicy) -> AppBrainPolicy:
        self.calls.append(("set_app_policy", {"policy": policy}))
        self.policy = policy
        self.saved_policies.append(policy)
        return policy

    def generate_text(
        self,
        prompt: str,
        *,
        tier: BrainTier | str = BrainTier.FAST,
        system_instruction: str = "",
        allow_paid: bool | None = None,
        on_action: Any = None,
    ) -> BrainGenerationResult:
        _ = on_action
        self.calls.append(
            (
                "generate_text",
                {
                    "prompt": prompt,
                    "tier": tier,
                    "system_instruction": system_instruction,
                    "allow_paid": allow_paid,
                },
            )
        )
        return BrainGenerationResult(
            text="Synthetisierte Faktenantwort.",
            tier=BrainTier.DEEP,
            model_used="brain-text-free",
            citations=[
                BrainCitation(url="https://example.org/text", title="Text Quelle", snippet="Beleg"),
            ],
            warnings=["Free-Quota-Hinweis"],
        )

    def generate_structured(
        self,
        prompt: str,
        schema_cls: type[BaseModel],
        *,
        tier: BrainTier | str = BrainTier.FAST,
        system_instruction: str = "",
        allow_paid: bool | None = None,
    ) -> tuple[BaseModel, str]:
        self.calls.append(
            (
                "generate_structured",
                {
                    "prompt": prompt,
                    "schema_cls": schema_cls,
                    "tier": tier,
                    "system_instruction": system_instruction,
                    "allow_paid": allow_paid,
                },
            )
        )
        if "subtopics" in schema_cls.model_fields:
            subtopics = [
                {
                    "title": f"Teilgebiet {idx}",
                    "guiding_question": f"Was sind die Kernfakten zu Aspekt {idx}?",
                    "search_queries": [f"thema aspekt {idx} kennzahlen"],
                }
                for idx in range(1, self.subtopic_count + 1)
            ]
            return (
                schema_cls.model_validate(
                    {
                        "normalized_title": "AI-Brain Recherchebericht",
                        "objective_summary": "Knappe Zusammenfassung.",
                        "subtopics": subtopics,
                    }
                ),
                "brain-planner-free",
            )
        if "body_markdown" in schema_cls.model_fields:
            return (
                schema_cls.model_validate(
                    {
                        "report_title": "AI-Brain Recherchebericht",
                        "executive_summary": "Erfolgreich über AI-Brain erstellt.",
                        "key_takeaways": ["Fakt 1 aus AI-Brain"],
                        "body_markdown": "- **Fakt 1**: Belegt durch [Quelle](https://example.org/a).",
                    }
                ),
                "brain-synth-free",
            )
        return schema_cls.model_validate({"title": "Strukturiert", "score": 95}), "brain-struct-free"

    def ask(
        self,
        query: str,
        *,
        tier: BrainTier | str = BrainTier.STANDARD,
        language: str = "de",
        system_instruction: str = "",
        allow_paid: bool | None = None,
        use_maps: bool | None = None,
        on_action: Any = None,
    ) -> BrainGenerationResult:
        _ = on_action
        self.calls.append(
            (
                "ask",
                {
                    "query": query,
                    "tier": tier,
                    "language": language,
                    "system_instruction": system_instruction,
                    "allow_paid": allow_paid,
                    "use_maps": use_maps,
                },
            )
        )
        return BrainGenerationResult(
            text="- **Fakt 1**: Verifizierte Quelle ([Beispiel](https://example.org/a)).",
            tier=BrainTier.DEEP,
            model_used="brain-ask-free",
            citations=[
                BrainCitation(url="https://example.org/a", title="Beispiel A", snippet="Snippet A"),
                BrainCitation(url="javascript:alert(1)", title="XSS Versuch", snippet="Bad"),
            ],
            warnings=["Ask-Hinweis"],
        )

    def close(self) -> None:
        self.closed = True


class TestBrainGatewayAndFactory:
    def test_auto_tier_defaults_and_citation_sanitization(self) -> None:
        brain = _FakeBrain()
        gw = BrainResearchGateway(brain=brain)

        text_res = gw.generate_text("Prompt Text", system_instruction="Sys Text")
        assert text_res.text == "Synthetisierte Faktenantwort."
        assert "Free-Quota-Hinweis" in gw.get_warnings()

        struct_res = gw.generate_structured("Prompt Struct", "Sys Struct", _SampleSchema)
        assert struct_res == _SampleSchema(title="Strukturiert", score=95)

        grounded_res = gw.generate_grounded("Saubere Suchanfrage", "Sys Ask")
        assert [c.url for c in grounded_res.citations] == ["https://example.org/a"]

        by_action = {name: kwargs for name, kwargs in brain.calls}
        assert by_action["generate_text"]["tier"] == "auto"
        assert by_action["generate_text"]["allow_paid"] is None
        assert by_action["generate_structured"]["tier"] == "auto"
        assert by_action["generate_structured"]["allow_paid"] is None
        assert by_action["ask"]["tier"] == "auto"
        assert by_action["ask"]["allow_paid"] is None
        assert by_action["ask"]["use_maps"] is None

    def test_job_tier_override_caches_policy_and_respects_budget_and_maps(self) -> None:
        brain_free = _FakeBrain(
            policy=AppBrainPolicy(
                llm_tier=BrainTier.DEEP,
                search_tier=BrainTier.STANDARD,
                maps_mode="off",
                allow_paid=False,
            )
        )
        gw_fast = BrainResearchGateway(brain=brain_free, tier_override="Fast")
        gw_fast.generate_structured("Plan", "Sys", _SampleSchema)
        gw_fast.generate_grounded("Suche", "Sys")
        gw_fast.generate_text("Text", "Sys")

        # Policy darf nur einmal pro Job geladen werden (kein wiederholter DB-Roundtrip)
        policy_calls = [n for n, _ in brain_free.calls if n == "get_app_policy"]
        assert len(policy_calls) == 1

        ask_call = [k for n, k in brain_free.calls if n == "ask"][0]
        assert ask_call["tier"] == "fast"
        assert ask_call["allow_paid"] is False
        assert ask_call["use_maps"] is False

        brain_paid = _FakeBrain(
            policy=AppBrainPolicy(
                llm_tier=BrainTier.DEEP,
                search_tier=BrainTier.STANDARD,
                maps_mode="always",
                allow_paid=True,
            )
        )
        gw_std = BrainResearchGateway(brain=brain_paid, tier_override="standard")
        gw_std.generate_grounded("Suche München", "Sys")
        ask_paid = [k for n, k in brain_paid.calls if n == "ask"][0]
        assert ask_paid["tier"] == "standard"
        assert ask_paid["allow_paid"] is True
        assert ask_paid["use_maps"] is True

    def test_override_fails_closed_to_free_and_ask_falls_back_to_generate_text(self) -> None:
        brain = _FakeBrain()
        brain.get_app_policy = MagicMock(side_effect=RuntimeError("Turso timeout"))  # type: ignore[method-assign]
        gw = BrainResearchGateway(brain=brain, tier_override="fast")
        gw.generate_text("Prompt", "Sys")
        text_call = [k for n, k in brain.calls if n == "generate_text"][0]
        assert text_call["tier"] == "fast"
        assert text_call["allow_paid"] is False

        brain.ask = MagicMock(side_effect=BrainProviderError("Search down"))  # type: ignore[method-assign]
        res = gw.generate_grounded("Query", "Sys")
        assert res.text == "Synthetisierte Faktenantwort."

        brain.generate_structured = MagicMock(side_effect=BrainProviderError("Down"))  # type: ignore[method-assign]
        with pytest.raises(LLMProviderError, match="AI-Brain Strukturanalyse fehlgeschlagen"):
            gw.generate_structured("Prompt", "Sys", _SampleSchema)

    def test_create_research_gateway_requires_ai_brain_key(self) -> None:
        fake_brain = _FakeBrain()
        with (
            patch("src.research.brain_gateway.is_ai_brain_configured", return_value=True),
            patch("src.research.brain_gateway.connect_ai_brain", return_value=fake_brain),
        ):
            gw = create_research_gateway()
            assert isinstance(gw, BrainResearchGateway)
            gw.close()
            assert fake_brain.closed is True

        with (
            patch("src.research.brain_gateway.is_ai_brain_configured", return_value=False),
            pytest.raises(LLMProviderError, match="AI_BRAIN_KEY"),
        ):
            create_research_gateway()


class TestSinglePassAndDeepResearchPipeline:
    def test_standard_uses_pure_single_pass_and_clean_search_queries(self) -> None:
        assert validate_brain_tier("Fast") == "fast"
        assert validate_brain_tier("") == "auto"
        with pytest.raises(InputValidationError):
            validate_brain_tier("ultra")

        req = validate_research_request(
            topic="Festkörperbatterien 2026",
            depth=ResearchDepth.STANDARD,
            brain_tier="fast",
        )
        repo = SqlResearchRepository(SqliteExecutor(":memory:"))
        repo.initialize_schema()
        job = repo.create_job(req)

        brain = _FakeBrain(subtopic_count=5)
        gw = BrainResearchGateway(brain=brain)
        orchestrator = ResearchOrchestrator(AppSettings(), repo, gw)
        report = orchestrator.execute_job(job.id, worker_id="single-pass-worker")

        assert report is not None
        done_job = repo.get_job(job.id)
        assert done_job is not None
        assert done_job.status == JobStatus.COMPLETED

        # Reiner Single-Pass für Standard: 1 Plan + 5 Subtopic-Asks + 1 Synthese = exakt 7 Calls!
        struct_calls = [k for n, k in brain.calls if n == "generate_structured"]
        ask_calls = [k for n, k in brain.calls if n == "ask"]
        assert len(struct_calls) == 2
        assert len(ask_calls) == 5
        assert all(c["tier"] == "fast" and c["allow_paid"] is False for c in [*struct_calls, *ask_calls])

        # Suchanfragen an brain.ask enthalten KEIN Prompt-Boilerplate ("Gesamtthema:" / "Liefere maximal")
        for call in ask_calls:
            assert "Gesamtthema:" not in call["query"]
            assert "Liefere maximal" not in call["query"]
            assert len(call["query"]) <= 220
            assert "Leitfrage:" in call["system_instruction"]

        repo.close()

    def test_deep_research_adds_baseline_and_global_verification_while_staying_single_pass(self) -> None:
        repo = SqlResearchRepository(SqliteExecutor(":memory:"))
        repo.initialize_schema()
        job = repo.create_job(ResearchRequest(topic="Quantenkryptographie 2026", depth=ResearchDepth.DEEP))

        brain = _FakeBrain(subtopic_count=8)
        gw = BrainResearchGateway(brain=brain)
        report = ResearchOrchestrator(AppSettings(), repo, gw).execute_job(job.id, worker_id="deep-worker")

        assert report is not None
        struct_calls = [k for n, k in brain.calls if n == "generate_structured"]
        ask_calls = [k for n, k in brain.calls if n == "ask"]
        # Deep: 1 Plan + 1 Synthese = 2 structured; 1 Baseline + 8 Subtopics + 1 Global Fact-Check = 10 asks (12 total!)
        assert len(struct_calls) == 2
        assert len(ask_calls) == 10
        assert any("Voranalyse" in c["system_instruction"] for c in ask_calls)
        assert any("Fact-Checker" in c["system_instruction"] for c in ask_calls)
        # Synthese-Prompt enthält sowohl Baseline als auch Gegenprüfung
        synth_prompt = struct_calls[-1]["prompt"]
        assert "Deep-Voranalyse:" in synth_prompt
        assert "Kritische Gegenprüfung" in synth_prompt
        repo.close()

    def test_cli_worker_executes_pure_ai_brain_and_fails_without_key(self, tmp_path: Path) -> None:
        db_file = tmp_path / "worker_brain.db"
        settings = AppSettings(sqlite_path=str(db_file))
        repo = SqlResearchRepository(SqliteExecutor(str(db_file)))
        repo.initialize_schema()
        job = repo.create_job(ResearchRequest(topic="CLI Worker Brain Test", depth=ResearchDepth.QUICK))
        repo.close()

        with (
            patch("src.worker.cli_worker.load_app_settings", return_value=settings),
            patch("src.worker.cli_worker.is_ai_brain_configured", return_value=False),
        ):
            assert run_worker_cli(["--job-id", job.id]) == 1

        fake_brain = _FakeBrain(subtopic_count=2)
        with (
            patch("src.worker.cli_worker.load_app_settings", return_value=settings),
            patch("src.worker.cli_worker.is_ai_brain_configured", return_value=True),
            patch("src.research.brain_gateway.is_ai_brain_configured", return_value=True),
            patch("src.research.brain_gateway.connect_ai_brain", return_value=fake_brain),
        ):
            assert run_worker_cli(["--job-id", job.id]) == 0
            assert fake_brain.closed is True

        verify_repo = SqlResearchRepository(SqliteExecutor(str(db_file)))
        finished = verify_repo.get_job(job.id)
        assert finished is not None
        assert finished.status == JobStatus.COMPLETED
        verify_repo.close()


class TestAiBrainUiOptionsAndCleanup:
    def test_rules_tab_renders_ai_brain_options_online_and_saves_policy(self, tmp_path: Path) -> None:
        db_file = tmp_path / "ui_brain_opts.db"
        settings = AppSettings(sqlite_path=str(db_file), app_password="")
        repo = SqlResearchRepository(SqliteExecutor(str(db_file)))
        repo.initialize_schema()
        fake_brain = _FakeBrain()

        def _entry() -> None:
            from src.ui.app import run_streamlit_app as _run

            _run()

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("src.ui.app.load_app_settings", lambda: settings)
            mp.setattr("src.ui.views.new_research_view.is_ai_brain_configured", lambda: True)
            mp.setattr("src.ui.views.ai_brain_options_editor.is_ai_brain_configured", lambda: True)
            mp.setattr("src.ui.views.ai_brain_options_editor.connect_ai_brain", lambda caller="Research-Bot": fake_brain)
            mp.setattr("src.ui.views.active_jobs_view.JobDispatcher.auto_recover_stale_jobs", lambda *_a, **_kw: 0)

            at = AppTest.from_function(_entry).run()
            assert not at.exception

            # Kein "Routing & Tools" Button mehr vorhanden!
            assert not any("Routing" in b.label for b in at.button)

            submit_btn = [b for b in at.button if "Recherche starten" in b.label][0]
            assert submit_btn.disabled is False

            at.button(key="sidebar_nav_rules").click().run()
            assert not at.exception
            captions = " ".join(c.value for c in at.main.caption)
            assert "🟢 **Online**" in captions
            assert "Budget: **Free**" in captions

            at.selectbox(key="ai_brain_llm_tier").set_value("fast")
            at.selectbox(key="ai_brain_search_tier").set_value("deep")
            at.selectbox(key="ai_brain_maps_mode").set_value("always")
            at.checkbox(key="ai_brain_allow_paid").set_value(True)

            save_btn = [b for b in at.button if "AI-Brain Optionen speichern" in b.label][0]
            save_btn.click().run()
            assert not at.exception

            assert fake_brain.saved_policies == [
                AppBrainPolicy(
                    llm_tier=BrainTier.FAST,
                    search_tier=BrainTier.DEEP,
                    maps_mode="always",
                    allow_paid=True,
                )
            ]

        repo.close()

    def test_rules_tab_offline_and_readonly_disable_controls(self, tmp_path: Path) -> None:
        db_file = tmp_path / "ui_brain_offline.db"
        settings = AppSettings(sqlite_path=str(db_file), app_password="")
        repo = SqlResearchRepository(SqliteExecutor(str(db_file)))
        repo.initialize_schema()

        def _entry() -> None:
            from src.ui.app import run_streamlit_app as _run

            _run()

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("src.ui.app.load_app_settings", lambda: settings)
            mp.setattr("src.ui.views.new_research_view.is_ai_brain_configured", lambda: False)
            mp.setattr("src.ui.views.ai_brain_options_editor.is_ai_brain_configured", lambda: False)
            mp.setattr("src.ui.views.active_jobs_view.JobDispatcher.auto_recover_stale_jobs", lambda *_a, **_kw: 0)

            at_off = AppTest.from_function(_entry).run()
            submit_btn = [b for b in at_off.button if "Recherche starten" in b.label][0]
            assert submit_btn.disabled is True

            at_off.button(key="sidebar_nav_rules").click().run()
            assert not at_off.exception
            captions = " ".join(c.value for c in at_off.main.caption)
            assert "🔴 **Offline**" in captions
            assert at_off.selectbox(key="ai_brain_llm_tier").disabled is True
            assert at_off.checkbox(key="ai_brain_allow_paid").disabled is True

        fake_brain = _FakeBrain()
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("src.ui.app.load_app_settings", lambda: settings)
            mp.setattr("src.ui.app.determine_session_role", lambda _s: AuthRole.READONLY)
            mp.setattr("src.ui.app.check_login_gate", lambda _s, _r: True)
            mp.setattr("src.ui.views.ai_brain_options_editor.is_ai_brain_configured", lambda: True)
            mp.setattr("src.ui.views.ai_brain_options_editor.connect_ai_brain", lambda caller="Research-Bot": fake_brain)
            mp.setattr("src.ui.views.active_jobs_view.JobDispatcher.auto_recover_stale_jobs", lambda *_a, **_kw: 0)

            at_ro = AppTest.from_function(_entry).run()
            at_ro.button(key="sidebar_nav_rules").click().run()
            assert not at_ro.exception
            assert at_ro.selectbox(key="ai_brain_llm_tier").disabled is True
            assert at_ro.checkbox(key="ai_brain_allow_paid").disabled is True

        repo.close()

    def test_new_research_persists_brain_tier_and_jobs_hide_legacy_model_badges(self, tmp_path: Path) -> None:
        db_file = tmp_path / "ui_job_tier.db"
        settings = AppSettings(sqlite_path=str(db_file), app_password="")
        repo = SqlResearchRepository(SqliteExecutor(str(db_file)))
        repo.initialize_schema()

        def _entry() -> None:
            from src.ui.app import run_streamlit_app as _run

            _run()

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("src.ui.app.load_app_settings", lambda: settings)
            mp.setattr("src.ui.views.new_research_view.is_ai_brain_configured", lambda: True)
            mp.setattr("src.ui.views.new_research_view.JobDispatcher.dispatch", lambda *_a, **_kw: "Turbo")
            mp.setattr("src.ui.views.active_jobs_view.JobDispatcher.auto_recover_stale_jobs", lambda *_a, **_kw: 0)

            at = AppTest.from_function(_entry).run()
            assert not at.exception

            tier_sb = at.selectbox(key="new_research_brain_tier")
            assert list(tier_sb.options) == ["Auto (App-Option)", "Fast", "Standard", "Deep"]
            tier_sb.set_value("fast")
            topic_input = [inp for inp in at.text_input if "Recherche-Thema" in inp.label][0]
            topic_input.set_value("Schnellrecherche mit Fast Tier")
            submit_btn = [b for b in at.button if "Recherche starten" in b.label][0]
            submit_btn.click().run()
            assert not at.exception

            jobs = repo.list_jobs(limit=1)
            assert len(jobs) == 1
            assert jobs[0].brain_tier == "fast"

            # Jobs-Tab darf keinerlei alte Modell-Kennzeichnungen wie "🤖" oder "gemini-" anzeigen
            job_captions = " ".join(c.value for c in at.main.caption)
            assert "🤖" not in job_captions
            assert "gemini-" not in job_captions
            assert "🧠 `Fast`" in job_captions

        repo.close()
