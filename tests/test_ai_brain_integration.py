"""Tests für reine AI-Brain-Integration (1:1 Tier-Bindung, Geo-Smart Maps, Fact-Enrichment & UI)."""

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
from ai_brain.exceptions import BrainProviderError
from pydantic import BaseModel
from src.config.settings import AppSettings
from src.domain.enums import AuthRole, JobStatus, ResearchDepth
from src.domain.exceptions import LLMProviderError
from src.domain.models import ResearchRequest, SubTopicPlan
from src.research.brain_client import normalize_brain_tier
from src.research.brain_gateway import BrainResearchGateway, create_research_gateway
from src.research.investigator import build_clean_search_query, has_local_place_intent
from src.research.orchestrator import ResearchOrchestrator
from src.security.sanitization import validate_research_request
from src.storage.executor import SqliteExecutor
from src.storage.repository import SqlResearchRepository
from src.worker.cli_worker import run_worker_cli
from streamlit.testing.v1 import AppTest


class _SampleSchema(BaseModel):
    title: str
    score: int


class _FakeBrain:
    """Deterministisches AI-Brain-Double für schnelle, netzwerkfreie Tests."""

    def __init__(
        self,
        policy: AppBrainPolicy | None = None,
        subtopic_count: int = 2,
        enrichment_queries: list[str] | None = None,
    ) -> None:
        self.policy = policy or AppBrainPolicy(
            llm_tier=BrainTier.STANDARD,
            search_tier=BrainTier.STANDARD,
            maps_mode="auto",
            allow_paid=False,
        )
        self.subtopic_count = subtopic_count
        self.enrichment_queries = enrichment_queries if enrichment_queries is not None else []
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
        slug = "-".join(query.lower().split()[:3])
        return BrainSearchResult(
            query=query,
            tier=BrainTier(str(tier)),
            citations=[
                BrainCitation(
                    url=f"https://www.yelp.de/search?find_desc={slug}&find_loc=Alt-Mahlsdorf+100",
                    title="Yelp Suche (soll nicht gescrapt werden)",
                    snippet="Allgemeine Suchliste",
                ),
                BrainCitation(
                    url=f"https://www.google.com/maps/place/?q={slug}",
                    title="Google Maps Shell (soll nicht gescrapt werden)",
                    snippet="Maps Link",
                ),
                BrainCitation(
                    url=f"https://restaurantguru.de/{slug}-berlin",
                    title=f"{query[:30]} – Restaurant Guru",
                    snippet="Bewertung 4,7 ★ (184 Bewertungen), Durchschnittspreis 14–18 €, Hönower Str. 62, 12623 Berlin",
                ),
            ],
            tools_executed=["yahoo_search"],
        )

    def fetch_page(self, url: str, *, allow_paid: bool = False) -> BrainFetchedPage:
        self.calls.append(("fetch_page", {"url": url, "allow_paid": allow_paid}))
        return BrainFetchedPage(
            url=url,
            title="Detailprofil",
            text_content="4,7 von 5 Sternen (184 Bewertungen). Hauptgerichte 12–18 €. Adresse: Hönower Str. 62, 12623 Berlin.",
            extractor_used="direct_http_fetch",
        )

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
            text=(
                "- **AN LA NO** | 4,7 ★ (184) | ~15 € | Hönower Str. 62, 12623 Berlin "
                "| [Restaurant Guru](https://restaurantguru.de/an-la-berlin)"
            ),
            tier=BrainTier.STANDARD,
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
                    "search_queries": [f"thema aspekt {idx} kennzahlen", f"zweite query {idx}"],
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
        if "enrichment_queries" in schema_cls.model_fields:
            return (
                schema_cls.model_validate(
                    {
                        "missing_details_summary": "Fehlende Bewertungen, Durchschnittspreise, Adressen und Links.",
                        "enrichment_queries": list(self.enrichment_queries),
                    }
                ),
                "brain-gap-audit-free",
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
            text="- **El Portal**: 4,6/5 Sterne, Ø 35–45 € p. P., Calle Bilbao 2, Alicante ([Maps](https://example.org/a)).",
            tier=BrainTier.STANDARD,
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
    def test_direct_tier_binding_geo_smart_maps_and_citation_sanitization(self) -> None:
        brain = _FakeBrain()
        gw = BrainResearchGateway(brain=brain, tier="standard")

        text_res = gw.generate_text("Prompt Text", system_instruction="Sys Text")
        assert "AN LA NO" in text_res.text
        assert "Free-Quota-Hinweis" in gw.get_warnings()

        struct_res = gw.generate_structured("Prompt Struct", "Sys Struct", _SampleSchema)
        assert struct_res == _SampleSchema(title="Strukturiert", score=95)

        grounded_plain = gw.generate_grounded("Saubere Suchanfrage", "Sys Ask", prefer_maps=False)
        assert [c.url for c in grounded_plain.citations] == ["https://example.org/a"]

        grounded_local = gw.generate_grounded("Tapas Bars Alicante Adresse", "Sys Ask", prefer_maps=True)
        assert grounded_local.text

        # Policy darf nur einmal pro Gateway-Instanz geladen werden (Caching)
        policy_calls = [n for n, _ in brain.calls if n == "get_app_policy"]
        assert len(policy_calls) == 1

        text_call = [k for n, k in brain.calls if n == "generate_text"][0]
        struct_call = [k for n, k in brain.calls if n == "generate_structured"][0]
        ask_calls = [k for n, k in brain.calls if n == "ask"]

        assert text_call["tier"] == "standard"
        assert text_call["allow_paid"] is False
        assert struct_call["tier"] == "standard"
        assert struct_call["allow_paid"] is False
        assert ask_calls[0]["tier"] == "standard"
        assert ask_calls[0]["use_maps"] is None
        # Geo-Smart: maps_mode='auto' + prefer_maps=True -> use_maps=True
        assert ask_calls[1]["use_maps"] is True

    def test_maps_off_and_always_override_geo_smart_and_respect_paid_policy(self) -> None:
        brain_off = _FakeBrain(
            policy=AppBrainPolicy(
                llm_tier=BrainTier.DEEP,
                search_tier=BrainTier.STANDARD,
                maps_mode="off",
                allow_paid=False,
            )
        )
        gw_fast = BrainResearchGateway(brain=brain_off, tier="Fast")
        gw_fast.generate_grounded("Tapas Bars Alicante", "Sys", prefer_maps=True)

        ask_off = [k for n, k in brain_off.calls if n == "ask"][0]
        assert ask_off["tier"] == "fast"
        assert ask_off["allow_paid"] is False
        # Explizites maps_mode='off' darf NIEMALS durch prefer_maps=True ausgehebelt werden
        assert ask_off["use_maps"] is False

        brain_paid = _FakeBrain(
            policy=AppBrainPolicy(
                llm_tier=BrainTier.FAST,
                search_tier=BrainTier.FAST,
                maps_mode="always",
                allow_paid=True,
            )
        )
        gw_deep = BrainResearchGateway(brain=brain_paid, tier="deep")
        gw_deep.generate_grounded("Quantenkryptographie", "Sys", prefer_maps=False)
        ask_paid = [k for n, k in brain_paid.calls if n == "ask"][0]
        assert ask_paid["tier"] == "deep"
        assert ask_paid["allow_paid"] is True
        assert ask_paid["use_maps"] is True

    def test_policy_error_fails_closed_to_free_and_ask_falls_back_to_generate_text(self) -> None:
        brain = _FakeBrain()
        brain.get_app_policy = MagicMock(side_effect=RuntimeError("Turso timeout"))  # type: ignore[method-assign]
        gw = BrainResearchGateway(brain=brain, tier="fast")
        gw.generate_text("Prompt", "Sys")
        text_call = [k for n, k in brain.calls if n == "generate_text"][0]
        assert text_call["tier"] == "fast"
        assert text_call["allow_paid"] is False

        brain.ask = MagicMock(side_effect=BrainProviderError("Search down"))  # type: ignore[method-assign]
        res = gw.generate_grounded("Query", "Sys")
        assert "AN LA NO" in res.text

        brain.generate_structured = MagicMock(side_effect=BrainProviderError("Down"))  # type: ignore[method-assign]
        with pytest.raises(LLMProviderError, match="AI-Brain Strukturanalyse fehlgeschlagen"):
            gw.generate_structured("Prompt", "Sys", _SampleSchema)

    def test_create_research_gateway_requires_ai_brain_key_and_normalizes_legacy_tiers(self) -> None:
        assert normalize_brain_tier("quick") == "fast"
        assert normalize_brain_tier("exhaustive") == "deep"
        assert normalize_brain_tier("Standard") == "standard"
        assert normalize_brain_tier("unknown") == "standard"

        fake_brain = _FakeBrain()
        with (
            patch("src.research.brain_gateway.is_ai_brain_configured", return_value=True),
            patch("src.research.brain_gateway.connect_ai_brain", return_value=fake_brain),
        ):
            gw = create_research_gateway(tier="deep")
            assert isinstance(gw, BrainResearchGateway)
            assert gw.tier == "deep"
            gw.close()
            assert fake_brain.closed is True

        with (
            patch("src.research.brain_gateway.is_ai_brain_configured", return_value=False),
            pytest.raises(LLMProviderError, match="AI_BRAIN_KEY"),
        ):
            create_research_gateway()


class TestSinglePassAndEnrichmentPipeline:
    def test_clean_search_query_never_glues_multiple_queries_and_preserves_focus_hints(self) -> None:
        sub = SubTopicPlan(
            index=1,
            title="Altstadt & Zentrum",
            guiding_question="Welche Tapas Bars lohnen sich?",
            search_queries=[
                "beste Tapas Bars Alicante Altstadt",
                "zweite ueberfluessige Query die nicht angeklebt werden darf",
            ],
        )
        q = build_clean_search_query(
            "Die besten Tapas Bars in Alicante",
            sub,
            focus_instructions="mit Bewertung, Durchschnittspreis und Adresse",
        )
        assert "beste Tapas Bars Alicante Altstadt" in q
        assert "ueberfluessige" not in q
        assert "Adresse" in q
        assert "Bewertung" in q
        assert len(q) <= 135

        assert has_local_place_intent("Die besten Tapas Bars in Alicante") is True
        assert has_local_place_intent("Hotels am Gardasee", "mit Adresse") is True
        assert has_local_place_intent("Quantenkryptographie 2026") is False

    def test_fast_mode_is_pure_single_pass_bound_to_fast_tier(self) -> None:
        req = validate_research_request(
            topic="Festkörperbatterien 2026",
            depth=ResearchDepth.FAST,
        )
        repo = SqlResearchRepository(SqliteExecutor(":memory:"))
        repo.initialize_schema()
        job = repo.create_job(req)

        brain = _FakeBrain(subtopic_count=3, enrichment_queries=["sollte nicht laufen"])
        gw = BrainResearchGateway(brain=brain)
        report = ResearchOrchestrator(AppSettings(), repo, gw).execute_job(job.id, worker_id="fast-worker")

        assert report is not None
        struct_calls = [k for n, k in brain.calls if n == "generate_structured"]
        ask_calls = [k for n, k in brain.calls if n == "ask"]
        search_calls = [k for n, k in brain.calls if n == "search"]
        # Fast: 1 Plan + 3 Subtopics + 1 Synthese = exakt 5 Calls, kein Enrichment!
        assert len(struct_calls) == 2
        assert len(ask_calls) == 3
        assert len(search_calls) == 0
        assert all(c["tier"] == "fast" and c["allow_paid"] is False for c in [*struct_calls, *ask_calls])
        for call in ask_calls:
            assert "Gesamtthema:" not in call["query"]
            assert "zweite query" not in call["query"]
            assert len(call["query"]) <= 135
        repo.close()

    def test_standard_mode_runs_entity_search_wave_filters_unscrapeable_urls_and_batch_extracts(self) -> None:
        repo = SqlResearchRepository(SqliteExecutor(":memory:"))
        repo.initialize_schema()
        job = repo.create_job(
            ResearchRequest(
                topic="Die besten vietnamesischen Restaurants Berlin Mahlsdorf",
                focus_instructions="mit Bewertung, Durchschnittspreis, Adresse und Link",
                depth=ResearchDepth.STANDARD,
            )
        )

        brain = _FakeBrain(
            subtopic_count=5,
            enrichment_queries=[
                "AN LA NO Berlin Mahlsdorf Bewertung Adresse Preise",
                "Lang Van Berlin Mahlsdorf Bewertung Adresse Preise",
                "Tran Asia Berlin Mahlsdorf Bewertung Adresse Preise",
                "Vietnam Quan Berlin Mahlsdorf Bewertung Adresse Preise",
                "Miss Saigon Berlin Mahlsdorf Bewertung Adresse Preise",
                "Sechste Query wird durch Standard-Limit 5 gekappt",
            ],
        )
        gw = BrainResearchGateway(brain=brain)
        report = ResearchOrchestrator(AppSettings(), repo, gw).execute_job(job.id, worker_id="std-worker")

        assert report is not None
        done_job = repo.get_job(job.id)
        assert done_job is not None
        assert done_job.status == JobStatus.COMPLETED

        struct_calls = [k for n, k in brain.calls if n == "generate_structured"]
        ask_calls = [k for n, k in brain.calls if n == "ask"]
        search_calls = [k for n, k in brain.calls if n == "search"]
        fetch_calls = [k for n, k in brain.calls if n == "fetch_page"]
        text_calls = [k for n, k in brain.calls if n == "generate_text"]

        # Standard: 1 Plan + 1 Gap-Audit + 1 Synthese = 3 structured; 5 Subtopic-Asks;
        # 5 schnelle Einzel-Entitäts-Suchen (0 LLM-Calls); max 3 Detail-Seiten; 1 Batch-Extraktion!
        assert len(struct_calls) == 3
        assert len(ask_calls) == 5
        assert len(search_calls) == 5
        assert len(fetch_calls) == 3
        assert len(text_calls) == 1
        assert all(
            c["tier"] == "standard" and c["allow_paid"] is False
            for c in [*struct_calls, *ask_calls, *search_calls, *text_calls]
        )
        # Unscrapeable URLs (yelp.de/search, google.com/maps) dürfen niemals gefetcht werden!
        for fc in fetch_calls:
            assert "yelp.de/search" not in fc["url"]
            assert "google.com/maps" not in fc["url"]
            assert "restaurantguru.de" in fc["url"]

        # Geo-Smart Maps aktiv bei Subtopic-Asks UND lokalen Einzel-Entitäts-Suchen unter maps_mode='auto'
        assert all(c["use_maps"] is True for c in ask_calls)
        assert all(c["use_maps"] is True for c in search_calls)
        # Lange ai_brain v0.22.1 Maps-Snippets (> 400 Zeichen) dürfen nicht abgeschnitten werden
        long_maps_snippet = "4,7 ★ (184 Bewertungen) · " + ("Adresse: Hönower Str. 62, 12623 Berlin · " * 12)
        converted = BrainResearchGateway(brain=brain).search_web("AN LA NO Berlin", prefer_maps=True)
        assert converted
        from src.research.brain_client import convert_brain_citations

        kept = convert_brain_citations(
            [BrainCitation(url="https://maps.google.com/?q=anlano", title="AN LA NO", snippet=long_maps_snippet)]
        )
        assert len(kept[0].snippet) > 450

        synth_prompt = struct_calls[-1]["prompt"]
        assert "Nachrecherchierte Detailfakten & Gegenprüfung:" in synth_prompt
        assert "Hönower Str. 62, 12623 Berlin" in synth_prompt
        repo.close()

    def test_deep_research_adds_baseline_and_enrichment_bound_to_deep_tier(self) -> None:
        repo = SqlResearchRepository(SqliteExecutor(":memory:"))
        repo.initialize_schema()
        job = repo.create_job(ResearchRequest(topic="Quantenkryptographie 2026", depth=ResearchDepth.DEEP))

        brain = _FakeBrain(
            subtopic_count=7,
            enrichment_queries=[f"PQC Standard {i} Benchmark 2026" for i in range(1, 10)],
        )
        gw = BrainResearchGateway(brain=brain)
        report = ResearchOrchestrator(AppSettings(), repo, gw).execute_job(job.id, worker_id="deep-worker")

        assert report is not None
        struct_calls = [k for n, k in brain.calls if n == "generate_structured"]
        ask_calls = [k for n, k in brain.calls if n == "ask"]
        search_calls = [k for n, k in brain.calls if n == "search"]
        fetch_calls = [k for n, k in brain.calls if n == "fetch_page"]
        text_calls = [k for n, k in brain.calls if n == "generate_text"]

        # Deep: 1 Plan + 1 Gap-Audit + 1 Synthese = 3 structured; 1 Baseline + 7 Subtopics = 8 asks;
        # 8 Einzel-Suchen (Cap 8), max 5 Detail-Fetches, 1 Batch-Extraktion!
        assert len(struct_calls) == 3
        assert len(ask_calls) == 8
        assert len(search_calls) == 8
        assert len(fetch_calls) == 5
        assert len(text_calls) == 1
        assert all(
            c["tier"] == "deep" and c["allow_paid"] is False
            for c in [*struct_calls, *ask_calls, *search_calls, *text_calls]
        )
        # Kein lokales Thema -> maps_mode='auto' lässt use_maps=None
        assert all(c["use_maps"] is None for c in ask_calls)
        synth_prompt = struct_calls[-1]["prompt"]
        assert "Deep-Voranalyse:" in synth_prompt
        assert "Nachrecherchierte Detailfakten & Gegenprüfung:" in synth_prompt
        repo.close()

    def test_cli_worker_executes_pure_ai_brain_and_fails_without_key(self, tmp_path: Path) -> None:
        db_file = tmp_path / "worker_brain.db"
        settings = AppSettings(sqlite_path=str(db_file))
        repo = SqlResearchRepository(SqliteExecutor(str(db_file)))
        repo.initialize_schema()
        job = repo.create_job(ResearchRequest(topic="CLI Worker Brain Test", depth=ResearchDepth.FAST))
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
    def test_rules_tab_renders_lean_ai_brain_options_without_tier_dropdowns_and_saves_policy(
        self, tmp_path: Path
    ) -> None:
        db_file = tmp_path / "ui_brain_opts.db"
        settings = AppSettings(sqlite_path=str(db_file), app_password="")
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
            assert not any("Routing" in b.label for b in at.button)

            submit_btn = [b for b in at.button if "Recherche starten" in b.label][0]
            assert submit_btn.disabled is False

            at.button(key="sidebar_nav_rules").click().run()
            assert not at.exception
            captions = " ".join(c.value for c in at.main.caption)
            assert "🟢 **Online**" in captions
            assert "Budget: **Free**" in captions

            # Standard AI-Tier & Standard Websearch-Tier sind vollständig entfernt!
            sb_keys = [getattr(sb, "key", None) for sb in at.selectbox]
            assert "ai_brain_llm_tier" not in sb_keys
            assert "ai_brain_search_tier" not in sb_keys
            assert "ai_brain_maps_mode" in sb_keys

            at.selectbox(key="ai_brain_maps_mode").set_value("always")
            at.checkbox(key="ai_brain_allow_paid").set_value(True)

            save_btn = [b for b in at.button if "AI-Brain Optionen speichern" in b.label][0]
            save_btn.click().run()
            assert not at.exception

            assert fake_brain.saved_policies == [
                AppBrainPolicy(
                    llm_tier=BrainTier.DEEP,
                    search_tier=BrainTier.STANDARD,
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
            assert at_off.selectbox(key="ai_brain_maps_mode").disabled is True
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
            assert at_ro.selectbox(key="ai_brain_maps_mode").disabled is True
            assert at_ro.checkbox(key="ai_brain_allow_paid").disabled is True

        repo.close()

    def test_new_research_fuses_mode_with_ai_brain_tier_and_hides_legacy_badges(self, tmp_path: Path) -> None:
        db_file = tmp_path / "ui_job_mode.db"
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

            # Kein separates AI-Brain-Tier-Dropdown mehr im Neu-Formular!
            sb_keys = [getattr(sb, "key", None) for sb in at.selectbox]
            assert "new_research_brain_tier" not in sb_keys

            mode_sb = [sb for sb in at.selectbox if sb.label == "⚡ Modus"][0]
            assert list(mode_sb.options) == ["⚡ Fast", "🔎 Standard", "🧠 Deep"]
            mode_sb.set_value(ResearchDepth.FAST)

            topic_input = [inp for inp in at.text_input if "Recherche-Thema" in inp.label][0]
            topic_input.set_value("Schnellrecherche im Fast-Modus")
            submit_btn = [b for b in at.button if "Recherche starten" in b.label][0]
            submit_btn.click().run()
            assert not at.exception

            jobs = repo.list_jobs(limit=1)
            assert len(jobs) == 1
            assert jobs[0].depth == ResearchDepth.FAST

            # Jobs-Tab zeigt `⚡ Fast` und keinerlei alte Modell-Kennzeichnungen
            job_captions = " ".join(c.value for c in at.main.caption)
            assert "🤖" not in job_captions
            assert "gemini-" not in job_captions
            assert "⚡ Fast" in job_captions

        repo.close()
