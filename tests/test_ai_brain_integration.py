"""Tests für AI-Brain Integration (Gateway, Tier-Override, Search, Fetch, Worker & UI-Optionen)."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from ai_brain import (
    AppBrainPolicy,
    BrainCitation,
    BrainFetchedPage,
    BrainGenerationResult,
    BrainSearchResult,
    BrainTier,
)
from ai_brain.exceptions import BrainProviderError, BrainSSRFError
from pydantic import BaseModel
from src.config.settings import AppSettings
from src.domain.domain_config import ModelRoutingConfig
from src.domain.enums import AuthRole, JobStatus, ResearchDepth
from src.domain.exceptions import InputValidationError, LLMProviderError, SSRFBlockedError
from src.domain.models import ResearchRequest, SourceCitation
from src.research.browser_tools import fetch_fallback_web_content
from src.research.gemini_client import (
    BrainResearchGateway,
    GeminiInteractionsGateway,
    create_research_gateway,
)
from src.research.multi_source_search import search_multi_source_tools
from src.research.orchestrator import ResearchOrchestrator
from src.research.web_fetcher import SafeWebFetcher
from src.security.sanitization import validate_brain_tier, validate_research_request
from src.storage.executor import SqliteExecutor
from src.storage.repository import SqlResearchRepository
from src.worker.cli_worker import run_worker_cli
from streamlit.testing.v1 import AppTest


class _SampleSchema(BaseModel):
    title: str
    score: int


class _FakeBrain:
    """Deterministischer AI-Brain-Double für Unit- und UI-Tests ohne Netzwerkzugriff."""

    def __init__(self, policy: AppBrainPolicy | None = None) -> None:
        self.policy = policy or AppBrainPolicy(
            llm_tier=BrainTier.DEEP,
            search_tier=BrainTier.STANDARD,
            maps_mode="auto",
            allow_paid=False,
        )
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
            return (
                schema_cls.model_validate(
                    {
                        "normalized_title": "AI-Brain Recherchebericht",
                        "objective_summary": "Knappe Zusammenfassung.",
                        "subtopics": [
                            {
                                "title": "Kernfakten",
                                "guiding_question": "Was sind die wichtigsten Fakten?",
                                "search_queries": ["ai brain fakten"],
                            }
                        ],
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

    def search(
        self,
        query: str,
        *,
        tier: BrainTier | str = BrainTier.STANDARD,
        language: str = "de",
        max_results: int = 8,
        allow_paid: bool | None = None,
        use_maps: bool | None = None,
        on_action: Any = None,
    ) -> BrainSearchResult:
        _ = on_action
        self.calls.append(
            (
                "search",
                {
                    "query": query,
                    "tier": tier,
                    "language": language,
                    "max_results": max_results,
                    "allow_paid": allow_paid,
                    "use_maps": use_maps,
                },
            )
        )
        return BrainSearchResult(
            query=query,
            tier=BrainTier.STANDARD,
            citations=[
                BrainCitation(url="https://example.org/s1", title="Treffer 1", snippet="Detail 1"),
                BrainCitation(url="javascript:void(0)", title="Unsafe", snippet="Ignored"),
            ],
            tools_executed=["duckduckgo"],
        )

    def fetch_page(self, url: str, *, allow_paid: bool = False) -> BrainFetchedPage:
        self.calls.append(("fetch_page", {"url": url, "allow_paid": allow_paid}))
        return BrainFetchedPage(
            url=url,
            title="AI-Brain Artikel",
            text_content="Sauber extrahierter Volltext via AI-Brain.",
            extractor_used="jina_reader",
        )

    def close(self) -> None:
        self.closed = True


class TestBrainResearchGatewayAndFactory:
    def test_auto_tier_defaults_pass_auto_and_allow_paid_none(self) -> None:
        brain = _FakeBrain()
        gw = BrainResearchGateway(AppSettings(), brain=brain)

        text_res = gw.generate_text("Prompt Text", system_instruction="Sys Text")
        assert text_res.text == "Synthetisierte Faktenantwort."
        assert text_res.model_used == "brain-text-free"
        assert "Free-Quota-Hinweis" in gw.get_warnings()

        struct_res = gw.generate_structured("Prompt Struct", "Sys Struct", _SampleSchema)
        assert struct_res == _SampleSchema(title="Strukturiert", score=95)

        grounded_res = gw.generate_grounded("Prompt Ask", "Sys Ask")
        assert grounded_res.model_used == "brain-ask-free"
        assert [c.url for c in grounded_res.citations] == ["https://example.org/a"]

        polled: list[bool] = []
        deep_res = gw.run_deep_research_agent(
            "Deep Prompt",
            agent_name="deep-agent",
            on_poll_tick=lambda: polled.append(True),
        )
        assert deep_res.model_used == "brain-ask-free"
        assert polled == [True]

        by_action = {name: kwargs for name, kwargs in brain.calls}
        assert by_action["generate_text"]["tier"] == "auto"
        assert by_action["generate_text"]["allow_paid"] is None
        assert by_action["generate_structured"]["tier"] == "auto"
        assert by_action["generate_structured"]["allow_paid"] is None
        assert by_action["ask"]["tier"] == "auto"
        assert by_action["ask"]["allow_paid"] is None
        assert by_action["ask"]["use_maps"] is None

    def test_job_tier_override_respects_global_allow_paid_and_maps_policy(self) -> None:
        # 1) Global allow_paid=False + maps_mode="off" + Job-Override "Fast"
        brain_free = _FakeBrain(
            policy=AppBrainPolicy(
                llm_tier=BrainTier.DEEP,
                search_tier=BrainTier.STANDARD,
                maps_mode="off",
                allow_paid=False,
            )
        )
        gw_fast = BrainResearchGateway(AppSettings(), brain=brain_free, tier_override="Fast")
        gw_fast.generate_structured("Plan", "Sys", _SampleSchema)
        gw_fast.generate_grounded("Suche", "Sys")
        gw_fast.generate_text("Text", "Sys")

        struct_call = [k for n, k in brain_free.calls if n == "generate_structured"][0]
        ask_call = [k for n, k in brain_free.calls if n == "ask"][0]
        text_call = [k for n, k in brain_free.calls if n == "generate_text"][0]
        assert struct_call["tier"] == "fast"
        assert struct_call["allow_paid"] is False
        assert ask_call["tier"] == "fast"
        assert ask_call["allow_paid"] is False
        assert ask_call["use_maps"] is False
        assert text_call["tier"] == "fast"
        assert text_call["allow_paid"] is False

        # 2) Global allow_paid=True + maps_mode="always" + Job-Override "Standard"
        brain_paid = _FakeBrain(
            policy=AppBrainPolicy(
                llm_tier=BrainTier.DEEP,
                search_tier=BrainTier.STANDARD,
                maps_mode="always",
                allow_paid=True,
            )
        )
        gw_std = BrainResearchGateway(AppSettings(), brain=brain_paid, tier_override="standard")
        gw_std.generate_grounded("Suche München", "Sys")
        ask_paid = [k for n, k in brain_paid.calls if n == "ask"][0]
        assert ask_paid["tier"] == "standard"
        assert ask_paid["allow_paid"] is True
        assert ask_paid["use_maps"] is True

    def test_job_tier_override_fails_closed_to_free_if_policy_lookup_fails(self) -> None:
        brain = _FakeBrain()
        brain.get_app_policy = MagicMock(side_effect=RuntimeError("Turso timeout"))  # type: ignore[method-assign]
        gw = BrainResearchGateway(AppSettings(), brain=brain, tier_override="fast")
        gw.generate_text("Prompt", "Sys")
        text_call = [k for n, k in brain.calls if n == "generate_text"][0]
        assert text_call["tier"] == "fast"
        assert text_call["allow_paid"] is False

    def test_grounded_falls_back_to_generate_text_on_ask_error_and_wraps_fatal_errors(self) -> None:
        brain = _FakeBrain()
        brain.ask = MagicMock(side_effect=BrainProviderError("Search down"))  # type: ignore[method-assign]
        gw = BrainResearchGateway(AppSettings(), brain=brain)
        res = gw.generate_grounded("Query", "Sys")
        assert res.model_used == "brain-text-free"

        brain.generate_structured = MagicMock(side_effect=BrainProviderError("All models down"))  # type: ignore[method-assign]
        with pytest.raises(LLMProviderError, match="AI-Brain Strukturanalyse fehlgeschlagen"):
            gw.generate_structured("Prompt", "Sys", _SampleSchema)

    def test_create_research_gateway_selects_brain_or_gemini_fallback(self) -> None:
        fake_brain = _FakeBrain()
        # 1) AI-Brain aktiv (auch ohne GEMINI_API_KEY!)
        with (
            patch("src.research.gemini_client.is_ai_brain_configured", return_value=True),
            patch("src.research.brain_gateway.connect_ai_brain", return_value=fake_brain),
        ):
            gw = create_research_gateway(AppSettings(gemini_api_key=""))
            assert isinstance(gw, BrainResearchGateway)
            gw.close()
            assert fake_brain.closed is True

        # 2) AI-Brain nicht konfiguriert -> GeminiInteractionsGateway
        with (
            patch("src.research.gemini_client.is_ai_brain_configured", return_value=False),
            patch("src.research.gemini_client.create_fast_genai_client", return_value=MagicMock()),
        ):
            gw_fb = create_research_gateway(AppSettings(gemini_api_key="valid_gemini_key"))
            assert isinstance(gw_fb, GeminiInteractionsGateway)

        # 3) AI-Brain Connect-Fehler mit vorhandenem GEMINI_API_KEY -> sauberer Fallback
        with (
            patch("src.research.gemini_client.is_ai_brain_configured", return_value=True),
            patch("src.research.brain_gateway.connect_ai_brain", side_effect=RuntimeError("Auth error")),
            patch("src.research.gemini_client.create_fast_genai_client", return_value=MagicMock()),
        ):
            gw_err_fb = create_research_gateway(AppSettings(gemini_api_key="valid_gemini_key"))
            assert isinstance(gw_err_fb, GeminiInteractionsGateway)

        # 4) AI-Brain Connect-Fehler ohne GEMINI_API_KEY -> LLMProviderError
        with (
            patch("src.research.gemini_client.is_ai_brain_configured", return_value=True),
            patch("src.research.brain_gateway.connect_ai_brain", side_effect=RuntimeError("Auth error")),
            pytest.raises(LLMProviderError),
        ):
            create_research_gateway(AppSettings(gemini_api_key=""))


class TestAiBrainSearchAndFetchIntegration:
    def test_multi_source_search_uses_ai_brain_first_and_honors_override(self) -> None:
        brain = _FakeBrain()
        with patch("src.research.multi_source_search.search_hackernews") as mock_hn:
            hits = search_multi_source_tools("Quantencomputer", language="de", max_results=5, brain=brain)
            assert len(hits) == 1
            assert hits[0].url == "https://example.org/s1"
            mock_hn.assert_not_called()

        search_call = [k for n, k in brain.calls if n == "search"][0]
        assert search_call["tier"] == "auto"
        assert search_call["allow_paid"] is None

        search_multi_source_tools("Quantencomputer", brain=brain, tier_override="fast")
        search_call_2 = [k for n, k in brain.calls if n == "search"][1]
        assert search_call_2["tier"] == "fast"
        assert search_call_2["allow_paid"] is False

    def test_multi_source_search_falls_back_to_local_tools_on_brain_error(self) -> None:
        brain = _FakeBrain()
        brain.search = MagicMock(side_effect=BrainProviderError("Network timeout"))  # type: ignore[method-assign]
        routing = ModelRoutingConfig(
            enable_duckduckgo_search=False,
            enable_reddit_search=False,
            enable_hackernews_search=True,
            enable_wikipedia_search=False,
            enable_arxiv_search=False,
        )
        local_hit = [SourceCitation(url="https://example.org/hn-fallback", title="HN Fallback", snippet="OK")]
        with patch("src.research.multi_source_search.search_hackernews", return_value=local_hit):
            hits = search_multi_source_tools("python", routing=routing, brain=brain)
            assert len(hits) == 1
            assert hits[0].url == "https://example.org/hn-fallback"

    def test_safe_web_fetcher_uses_ai_brain_enforces_ssrf_and_falls_back_on_error(self) -> None:
        brain = _FakeBrain()
        fetcher = SafeWebFetcher(
            dns_resolver=lambda _h, _p: ["93.184.216.34"],
            brain=brain,
        )
        # 1) Erfolg über brain.fetch_page(url)
        page = fetcher.fetch_page("https://example.org/article")
        assert page.title == "AI-Brain Artikel"
        assert "AI-Brain" in page.text_content
        assert any(n == "fetch_page" for n, _ in brain.calls)

        # 2) SSRF-Guard blockiert private IP VOR AI-Brain-Aufruf
        call_count_before = len(brain.calls)
        with pytest.raises(SSRFBlockedError):
            fetcher.fetch_page("http://127.0.0.1/secret")
        assert len(brain.calls) == call_count_before

        # 3) BrainSSRFError wird fail-closed als SSRFBlockedError durchgereicht
        brain.fetch_page = MagicMock(side_effect=BrainSSRFError("Blocked internal target"))  # type: ignore[method-assign]
        with pytest.raises(SSRFBlockedError):
            fetcher.fetch_page("https://example.org/ssrf-redirect")

        # 4) Nicht-SSRF-Fehler in brain.fetch_page fällt sauber auf Direkt-HTTP zurück
        brain.fetch_page = MagicMock(side_effect=BrainProviderError("Extractor timeout"))  # type: ignore[method-assign]
        ok_resp = MagicMock()
        ok_resp.status_code = 200
        ok_resp.headers = {"Content-Type": "text/html; charset=utf-8"}
        ok_resp.encoding = "utf-8"
        ok_resp.iter_content.return_value = [
            b"<html><head><title>Lokal</title></head><body><article>Direkt geladen.</article></body></html>"
        ]
        ok_resp.__enter__.return_value = ok_resp
        ok_resp.__exit__.return_value = False
        fetcher._session.get = MagicMock(return_value=ok_resp)  # type: ignore[method-assign]

        fallback_page = fetcher.fetch_page("https://example.org/direct")
        assert fallback_page.title == "Lokal"
        assert "Direkt geladen." in fallback_page.text_content
        fetcher.close()

    def test_browser_tools_fallback_uses_brain_and_property_safe_browserbase(self) -> None:
        brain = _FakeBrain()
        text, engine = fetch_fallback_web_content("https://example.org/doc", brain=brain)
        assert "AI-Brain" in text
        assert "AI-Brain" in engine

        # Prüft nebenbei den Fix für settings.has_browserbase_configured (Property statt Methode)
        settings_bb = AppSettings(browserbase_api_key="bb_valid_key")
        with (
            patch("src.research.browser_tools.is_ai_brain_configured", return_value=False),
            patch("src.research.browser_tools.fetch_via_browserbase", return_value="BB Text"),
        ):
            bb_text, bb_engine = fetch_fallback_web_content(
                "https://example.org/js",
                settings=settings_bb,
                enable_browserbase=True,
                enable_jina_reader=False,
            )
            assert bb_text == "BB Text"
            assert bb_engine == "Browserbase Cloud"


class TestStorageOrchestratorAndWorkerIntegration:
    def test_brain_tier_validation_persistence_and_orchestrator_propagation(self) -> None:
        assert validate_brain_tier("Fast") == "fast"
        assert validate_brain_tier("") == "auto"
        with pytest.raises(InputValidationError):
            validate_brain_tier("ultra")

        req = validate_research_request(topic="AI-Brain End-to-End", depth=ResearchDepth.QUICK, brain_tier="fast")
        assert req.brain_tier == "fast"

        repo = SqlResearchRepository(SqliteExecutor(":memory:"))
        repo.initialize_schema()
        job = repo.create_job(req)
        assert job.brain_tier == "fast"

        brain = _FakeBrain()
        gw = BrainResearchGateway(AppSettings(), brain=brain)
        fetcher = SafeWebFetcher(dns_resolver=lambda _h, _p: ["93.184.216.34"], brain=brain)
        orchestrator = ResearchOrchestrator(AppSettings(), repo, gw, fetcher)
        report = orchestrator.execute_job(job.id, worker_id="test-brain-worker")

        assert report is not None
        assert report.model_used == "brain-synth-free"
        done_job = repo.get_job(job.id)
        assert done_job is not None
        assert done_job.status == JobStatus.COMPLETED

        # Alle LLM-Calls im Job müssen das Job-Override `fast` + `allow_paid=False` verwendet haben
        llm_calls = [k for n, k in brain.calls if n in {"generate_structured", "ask", "generate_text"}]
        assert len(llm_calls) >= 3
        assert all(c["tier"] == "fast" and c["allow_paid"] is False for c in llm_calls)

        fetcher.close()
        repo.close()

    def test_cli_worker_runs_with_ai_brain_key_without_gemini_api_key(self, tmp_path: Path) -> None:
        db_file = tmp_path / "worker_brain.db"
        settings = AppSettings(gemini_api_key="", sqlite_path=str(db_file))
        repo = SqlResearchRepository(SqliteExecutor(str(db_file)))
        repo.initialize_schema()
        job = repo.create_job(ResearchRequest(topic="CLI Worker Brain Test", depth=ResearchDepth.QUICK))
        repo.close()

        fake_brain = _FakeBrain()
        with (
            patch("src.worker.cli_worker.load_app_settings", return_value=settings),
            patch("src.worker.cli_worker.is_ai_brain_configured", return_value=True),
            patch("src.research.gemini_client.is_ai_brain_configured", return_value=True),
            patch("src.research.brain_gateway.connect_ai_brain", return_value=fake_brain),
        ):
            rc = run_worker_cli(["--job-id", job.id])
            assert rc == 0
            assert fake_brain.closed is True

        verify_repo = SqlResearchRepository(SqliteExecutor(str(db_file)))
        finished = verify_repo.get_job(job.id)
        assert finished is not None
        assert finished.status == JobStatus.COMPLETED
        verify_repo.close()


class TestAiBrainUiOptions:
    def test_rules_tab_renders_ai_brain_options_online_and_saves_policy(self, tmp_path: Path) -> None:
        db_file = tmp_path / "ui_brain_opts.db"
        settings = AppSettings(gemini_api_key="", sqlite_path=str(db_file), app_password="")
        repo = SqlResearchRepository(SqliteExecutor(str(db_file)))
        repo.initialize_schema()
        fake_brain = _FakeBrain(
            policy=AppBrainPolicy(
                llm_tier=BrainTier.DEEP,
                search_tier=BrainTier.STANDARD,
                maps_mode="auto",
                allow_paid=False,
            )
        )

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

            # Tab 1: Submit-Button trotz fehlendem GEMINI_API_KEY aktiv (dank AI_BRAIN_KEY!)
            submit_btn = [b for b in at.button if "Recherche starten" in b.label][0]
            assert submit_btn.disabled is False

            # Wechsel in Rules-Tab -> AI-Brain Optionen Online
            at.button(key="sidebar_nav_rules").click().run()
            assert not at.exception
            captions = " ".join(c.value for c in at.main.caption)
            assert "🟢 **Online**" in captions
            assert "Budget: **Free**" in captions

            llm_sb = at.selectbox(key="ai_brain_llm_tier")
            search_sb = at.selectbox(key="ai_brain_search_tier")
            maps_sb = at.selectbox(key="ai_brain_maps_mode")
            paid_cb = at.checkbox(key="ai_brain_allow_paid")

            assert llm_sb.value == "deep"
            assert search_sb.value == "standard"
            assert maps_sb.value == "auto"
            assert paid_cb.value is False

            llm_sb.set_value("fast")
            search_sb.set_value("deep")
            maps_sb.set_value("always")
            paid_cb.set_value(True)

            save_btn = [b for b in at.button if "AI-Brain Optionen speichern" in b.label][0]
            save_btn.click().run()
            assert not at.exception

            assert len(fake_brain.saved_policies) == 1
            saved = fake_brain.saved_policies[0]
            assert saved == AppBrainPolicy(
                llm_tier=BrainTier.FAST,
                search_tier=BrainTier.DEEP,
                maps_mode="always",
                allow_paid=True,
            )

        repo.close()

    def test_rules_tab_ai_brain_options_fallback_and_readonly_disable_controls(self, tmp_path: Path) -> None:
        db_file = tmp_path / "ui_brain_fallback.db"
        settings = AppSettings(gemini_api_key="valid_key", sqlite_path=str(db_file), app_password="")
        repo = SqlResearchRepository(SqliteExecutor(str(db_file)))
        repo.initialize_schema()

        def _entry() -> None:
            from src.ui.app import run_streamlit_app as _run

            _run()

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("src.ui.app.load_app_settings", lambda: settings)
            mp.setattr("src.ui.views.ai_brain_options_editor.is_ai_brain_configured", lambda: False)
            mp.setattr("src.ui.views.active_jobs_view.JobDispatcher.auto_recover_stale_jobs", lambda *_a, **_kw: 0)
            at_fb = AppTest.from_function(_entry).run()
            at_fb.button(key="sidebar_nav_rules").click().run()
            assert not at_fb.exception
            captions = " ".join(c.value for c in at_fb.main.caption)
            assert "🟠 **Fallback**" in captions
            assert at_fb.selectbox(key="ai_brain_llm_tier").disabled is True
            assert at_fb.checkbox(key="ai_brain_allow_paid").disabled is True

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

    def test_new_research_view_persists_optional_job_brain_tier_override(self, tmp_path: Path) -> None:
        db_file = tmp_path / "ui_job_tier.db"
        settings = AppSettings(gemini_api_key="", sqlite_path=str(db_file), app_password="")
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
            assert tier_sb.value == "auto"

            tier_sb.set_value("fast")
            topic_input = [inp for inp in at.text_input if "Recherche-Thema" in inp.label][0]
            topic_input.set_value("Schnellrecherche mit Fast Tier")
            submit_btn = [b for b in at.button if "Recherche starten" in b.label][0]
            submit_btn.click().run()
            assert not at.exception

            jobs = repo.list_jobs(limit=1)
            assert len(jobs) == 1
            assert jobs[0].brain_tier == "fast"

        repo.close()
