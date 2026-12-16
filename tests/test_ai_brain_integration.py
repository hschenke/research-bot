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
    BrainStructuredResult,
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
            llm_tier=BrainTier.PAID,
            search_tier=BrainTier.PAID,
            maps_mode="auto",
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
        tier: BrainTier | str = BrainTier.PAID,
        language: str = "de",
        max_results: int = 8,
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

    def fetch_page(self, url: str) -> BrainFetchedPage:
        self.calls.append(("fetch_page", {"url": url}))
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
        tier: BrainTier | str = BrainTier.FREE,
        system_instruction: str = "",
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
                },
            )
        )
        return BrainGenerationResult(
            text=(
                "- **AN LA NO** | 4,7 ★ (184) | ~15 € | Hönower Str. 62, 12623 Berlin "
                "| [Restaurant Guru](https://restaurantguru.de/an-la-berlin)"
            ),
            tier=BrainTier.PAID,
            model_used="model-a + model-b",
            models_used=["model-a", "model-b"],
            merge_strategy="dual_merged",
            slot_results_count=2,
            budget_mode="hybrid",
            citations=[
                BrainCitation(url="https://example.org/text", title="Text Quelle", snippet="Beleg"),
            ],
            warnings=["Hybrid-Quota-Hinweis"],
        )

    def generate_structured(
        self,
        prompt: str,
        schema_cls: type[BaseModel],
        *,
        tier: BrainTier | str = BrainTier.FREE,
        system_instruction: str = "",
    ) -> tuple[BaseModel, str]:
        self.calls.append(
            (
                "generate_structured",
                {
                    "prompt": prompt,
                    "schema_cls": schema_cls,
                    "tier": tier,
                    "system_instruction": system_instruction,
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
        return (
            schema_cls.model_validate({"title": "Strukturiert", "score": 95}),
            "brain-struct-free + brain-struct-paid",
        )

    def ask(
        self,
        query: str,
        *,
        tier: BrainTier | str = BrainTier.PAID,
        language: str = "de",
        system_instruction: str = "",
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
                    "use_maps": use_maps,
                },
            )
        )
        return BrainGenerationResult(
            text="- **El Portal**: 4,6/5 Sterne, Ø 35–45 € p. P., Calle Bilbao 2, Alicante ([Maps](https://example.org/a)).",
            tier=BrainTier.PAID,
            model_used="brain-ask-free + brain-ask-paid",
            models_used=["brain-ask-free", "brain-ask-paid"],
            merge_strategy="dual_merged",
            slot_results_count=2,
            budget_mode="hybrid",
            citations=[
                BrainCitation(url="https://example.org/a", title="Beispiel A", snippet="Snippet A"),
                BrainCitation(url="javascript:alert(1)", title="XSS Versuch", snippet="Bad"),
            ],
            warnings=["Ask-Hinweis"],
        )

    def close(self) -> None:
        self.closed = True


class TestBrainGatewayAndFactory:
    def test_direct_tier_binding_auto_maps_and_citation_sanitization(self) -> None:
        # Keine globale AppBrainPolicy-Abfrage mehr; Tier & Auto-Maps laufen pro Job ohne allow_paid
        brain = _FakeBrain(
            policy=AppBrainPolicy(
                llm_tier=BrainTier.PAID,
                search_tier=BrainTier.PAID,
                maps_mode="off",
            )
        )
        gw = BrainResearchGateway(brain=brain, tier="paid")

        text_res = gw.generate_text("Prompt Text", system_instruction="Sys Text")
        assert "AN LA NO" in text_res.text
        assert "Hybrid-Quota-Hinweis" in gw.get_warnings()

        struct_res = gw.generate_structured("Prompt Struct", "Sys Struct", _SampleSchema)
        assert struct_res == _SampleSchema(title="Strukturiert", score=95)

        grounded_plain = gw.generate_grounded("Saubere Suchanfrage", "Sys Ask", prefer_maps=False)
        assert [c.url for c in grounded_plain.citations] == ["https://example.org/a"]

        grounded_local = gw.generate_grounded("Tapas Bars Alicante Adresse", "Sys Ask", prefer_maps=True)
        assert grounded_local.text

        # Keine globale AppBrainPolicy-Abfrage mehr (Tier & Auto-Maps laufen pro Job)
        assert [n for n, _ in brain.calls if n == "get_app_policy"] == []

        text_call = [k for n, k in brain.calls if n == "generate_text"][0]
        struct_call = [k for n, k in brain.calls if n == "generate_structured"][0]
        ask_calls = [k for n, k in brain.calls if n == "ask"]

        assert text_call["tier"] == "paid"
        assert "allow_paid" not in text_call
        assert struct_call["tier"] == "paid"
        assert "allow_paid" not in struct_call
        assert ask_calls[0]["tier"] == "paid"
        assert "allow_paid" not in ask_calls[0]
        assert ask_calls[0]["use_maps"] is None
        # Auto (Geo-Smart): prefer_maps=True aktiviert use_maps=True trotz Alt-Policy maps_mode='off'
        assert ask_calls[1]["use_maps"] is True

    def test_per_job_tier_isolation_and_permanent_auto_maps(self) -> None:
        brain = _FakeBrain(
            policy=AppBrainPolicy(
                llm_tier=BrainTier.FREE,
                search_tier=BrainTier.FREE,
                maps_mode="always",
            )
        )
        base_gw = BrainResearchGateway(brain=brain, tier="Free")
        paid_gw = base_gw.for_job(tier="paid")

        base_gw.generate_grounded("Tapas Bars Alicante", "Sys", prefer_maps=True)
        paid_gw.generate_grounded("Quantenkryptographie", "Sys", prefer_maps=False)
        paid_gw.search_web("Quantenkryptographie Benchmark", prefer_maps=False)
        paid_gw.search_web("AN LA NO Berlin Adresse", prefer_maps=True)
        paid_gw.fetch_page_text("https://restaurantguru.de/an-la-berlin")

        assert base_gw.tier == "free"
        assert paid_gw.tier == "paid"
        assert not hasattr(base_gw, "allow_paid")
        assert [n for n, _ in brain.calls if n == "get_app_policy"] == []

        ask_calls = [k for n, k in brain.calls if n == "ask"]
        assert ask_calls[0]["tier"] == "free"
        assert ask_calls[0]["use_maps"] is True

        assert ask_calls[1]["tier"] == "paid"
        # Maps Grounding bleibt strikt im Auto-Modus (kein 'always'-Override bei Nicht-Geo-Themen)
        assert ask_calls[1]["use_maps"] is None

        search_calls = [k for n, k in brain.calls if n == "search"]
        assert search_calls[0]["tier"] == "paid"
        assert search_calls[0]["use_maps"] is None
        assert search_calls[1]["tier"] == "paid"
        assert search_calls[1]["use_maps"] is True

        fetch_calls = [k for n, k in brain.calls if n == "fetch_page"]
        assert fetch_calls[0] == {"url": "https://restaurantguru.de/an-la-berlin"}

    def test_ask_falls_back_to_generate_text_preserving_tier_and_hybrid_result_and_structured_raises(
        self,
    ) -> None:
        brain = _FakeBrain()
        gw = BrainResearchGateway(brain=brain, tier="free")
        brain.ask = MagicMock(side_effect=BrainProviderError("Search down"))  # type: ignore[method-assign]
        res = gw.generate_grounded("Query", "Sys")
        assert "AN LA NO" in res.text
        text_call = [k for n, k in brain.calls if n == "generate_text"][0]
        assert text_call["tier"] == "free"
        assert "allow_paid" not in text_call

        brain.generate_structured = MagicMock(side_effect=BrainProviderError("Down"))  # type: ignore[method-assign]
        with pytest.raises(LLMProviderError, match="AI-Brain Strukturanalyse fehlgeschlagen"):
            gw.generate_structured("Prompt", "Sys", _SampleSchema)

    def test_create_research_gateway_requires_ai_brain_key_and_normalizes_legacy_tiers(self) -> None:
        assert normalize_brain_tier("free") == "free"
        assert normalize_brain_tier("fast") == "free"
        assert normalize_brain_tier("quick") == "free"
        assert normalize_brain_tier("paid") == "paid"
        assert normalize_brain_tier("Standard") == "paid"
        assert normalize_brain_tier("deep") == "paid"
        assert normalize_brain_tier("exhaustive") == "paid"
        assert normalize_brain_tier("unknown") == "free"

        fake_brain = _FakeBrain()
        with (
            patch("src.research.brain_gateway.is_ai_brain_configured", return_value=True),
            patch("src.research.brain_gateway.connect_ai_brain", return_value=fake_brain),
        ):
            gw = create_research_gateway(tier="deep")
            assert isinstance(gw, BrainResearchGateway)
            assert gw.tier == "paid"
            gw.close()
            assert fake_brain.closed is True

        with (
            patch("src.research.brain_gateway.is_ai_brain_configured", return_value=False),
            pytest.raises(LLMProviderError, match="AI_BRAIN_KEY"),
        ):
            create_research_gateway()

    def test_gateway_tracks_and_isolates_paid_cost_and_token_telemetry(self) -> None:
        class _TelemetryBrain(_FakeBrain):
            def generate_structured_with_details(
                self,
                prompt: str,
                schema_cls: type[BaseModel],
                *,
                tier: BrainTier | str = BrainTier.FREE,
                system_instruction: str = "",
            ) -> BrainStructuredResult[Any]:
                parsed, model_used = super().generate_structured(
                    prompt,
                    schema_cls,
                    tier=tier,
                    system_instruction=system_instruction,
                )
                is_paid = str(tier) == "paid"
                return BrainStructuredResult(
                    parsed=parsed,
                    model_used=model_used,
                    tier=BrainTier(str(tier)),
                    budget_mode="paid" if is_paid else "free",
                    input_tokens=1500,
                    output_tokens=400,
                    thought_tokens=200,
                    estimated_cost_usd=0.0045 if is_paid else 0.0,
                )

            def ask(
                self,
                query: str,
                *,
                tier: BrainTier | str = BrainTier.PAID,
                language: str = "de",
                system_instruction: str = "",
                use_maps: bool | None = None,
                on_action: Any = None,
            ) -> BrainGenerationResult:
                base = super().ask(
                    query,
                    tier=tier,
                    language=language,
                    system_instruction=system_instruction,
                    use_maps=use_maps,
                    on_action=on_action,
                )
                is_paid = str(tier) == "paid"
                return base.model_copy(
                    update={
                        "input_tokens": 2000,
                        "output_tokens": 600,
                        "thought_tokens": 100,
                        "estimated_cost_usd": 0.006 if is_paid else 0.0,
                    }
                )

        repo = SqlResearchRepository(SqliteExecutor(":memory:"))
        repo.initialize_schema()
        free_job = repo.create_job(ResearchRequest(topic="Telemetrie Free Test", depth=ResearchDepth.FREE))
        paid_job = repo.create_job(ResearchRequest(topic="Telemetrie Paid Test", depth=ResearchDepth.PAID))

        shared_gw = BrainResearchGateway(brain=_TelemetryBrain(subtopic_count=2))
        orchestrator = ResearchOrchestrator(AppSettings(), repo, shared_gw)

        free_rep = orchestrator.execute_job(free_job.id, worker_id="cost-worker")
        paid_rep = orchestrator.execute_job(paid_job.id, worker_id="cost-worker")
        assert free_rep is not None and paid_rep is not None

        reloaded_free = repo.get_report(free_job.id)
        reloaded_paid = repo.get_report(paid_job.id)
        assert reloaded_free is not None and reloaded_paid is not None

        assert reloaded_free.estimated_cost_usd == pytest.approx(0.0)
        assert reloaded_free.input_tokens > 0
        # Paid: 3 structured calls (3 * 0.0045 = 0.0135) + 2 subtopic asks (2 * 0.006 = 0.012) = 0.0255
        assert reloaded_paid.estimated_cost_usd == pytest.approx(0.0255)
        assert reloaded_paid.input_tokens == 3 * 1500 + 2 * 2000
        assert reloaded_paid.output_tokens == 3 * 400 + 2 * 600
        assert reloaded_paid.thought_tokens == 3 * 200 + 2 * 100
        repo.close()

    def test_runtime_tier_guard_falls_back_cleanly_for_legacy_ai_brain(self) -> None:
        from src.research.brain_client import resolve_runtime_brain_tier

        assert resolve_runtime_brain_tier("free", supported_tiers=frozenset({"free", "paid"})) == ("free", None)
        assert resolve_runtime_brain_tier("paid", supported_tiers=frozenset({"free", "paid"})) == ("paid", None)

        legacy_tiers = frozenset({"fast", "standard", "deep"})
        rt_free, warn_free = resolve_runtime_brain_tier("free", supported_tiers=legacy_tiers)
        rt_paid, warn_paid = resolve_runtime_brain_tier("paid", supported_tiers=legacy_tiers)
        assert rt_free == "fast" and warn_free is not None
        assert rt_paid == "deep" and warn_paid is not None

        class _LegacyBrain(_FakeBrain):
            def generate_text(
                self,
                prompt: str,
                *,
                tier: BrainTier | str = "fast",
                system_instruction: str = "",
                free_only: bool = False,
                on_action: Any = None,
            ) -> BrainGenerationResult:
                self.calls.append(("generate_text", {"tier": str(tier), "free_only": free_only}))
                return super().generate_text(
                    prompt,
                    tier=BrainTier.FREE,
                    system_instruction=system_instruction,
                    on_action=on_action,
                )

        legacy_brain = _LegacyBrain()
        with patch("src.research.brain_client.get_supported_brain_tiers", return_value=legacy_tiers):
            gw_free = BrainResearchGateway(brain=legacy_brain, tier="free")
            gw_paid = BrainResearchGateway(brain=legacy_brain, tier="paid")
            gw_free.generate_text("Free prompt")
            gw_paid.generate_text("Paid prompt")

        assert gw_free.tier == "free"
        assert gw_paid.tier == "paid"
        assert any("Kompatibilitäts-Fallback" in w for w in gw_free.get_warnings())
        text_calls = [k for n, k in legacy_brain.calls if n == "generate_text" and "free_only" in k]
        assert text_calls[0] == {"tier": "fast", "free_only": True}
        assert text_calls[1] == {"tier": "deep", "free_only": False}

    def test_tier_compatibility_and_stale_warning_helpers(self) -> None:
        from src.research.brain_client import (
            build_stale_ai_brain_warning,
            get_installed_ai_brain_version,
            is_ai_brain_tier_compatible,
        )

        assert is_ai_brain_tier_compatible(supported_tiers=frozenset({"free", "paid"})) is True
        assert is_ai_brain_tier_compatible(supported_tiers=frozenset()) is True
        assert is_ai_brain_tier_compatible(supported_tiers=frozenset({"fast", "standard", "deep"})) is False

        installed_ver = get_installed_ai_brain_version()
        assert isinstance(installed_ver, str) and installed_ver != ""

        with patch("src.research.brain_client.is_ai_brain_tier_compatible", return_value=True):
            assert build_stale_ai_brain_warning(github_worker_active=True) is None

        with (
            patch("src.research.brain_client.is_ai_brain_tier_compatible", return_value=False),
            patch("src.research.brain_client.get_installed_ai_brain_version", return_value="0.43.0"),
        ):
            gh_warn = build_stale_ai_brain_warning(github_worker_active=True)
            local_warn = build_stale_ai_brain_warning(github_worker_active=False)
            assert gh_warn is not None and "0.43.0" in gh_warn and "Reboot app" in gh_warn
            assert "GitHub-Actions-Worker" in gh_warn
            assert local_warn is not None and "0.43.0" in local_warn and "GitHub-Actions-Worker" not in local_warn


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

    def test_free_mode_runs_strictly_on_free_tier_with_capped_enrichment(self) -> None:
        req = validate_research_request(
            topic="Festkörperbatterien 2026",
            depth=ResearchDepth.FREE,
        )
        repo = SqlResearchRepository(SqliteExecutor(":memory:"))
        repo.initialize_schema()
        job = repo.create_job(req)

        brain = _FakeBrain(
            subtopic_count=5,
            enrichment_queries=[
                "Festkörperbatterie Energiedichte 2026",
                "Festkörperbatterie Kosten kWh 2026",
                "Festkörperbatterie Ladezeit Zyklen 2026",
                "Festkörperbatterie Hersteller Serienstart",
                "Festkörperbatterie Sicherheit Brandtest",
                "Sechste Query wird durch Limit 5 gekappt",
            ],
        )
        gw = BrainResearchGateway(brain=brain)
        report = ResearchOrchestrator(AppSettings(), repo, gw).execute_job(job.id, worker_id="free-worker")

        assert report is not None
        struct_calls = [k for n, k in brain.calls if n == "generate_structured"]
        ask_calls = [k for n, k in brain.calls if n == "ask"]
        search_calls = [k for n, k in brain.calls if n == "search"]
        text_calls = [k for n, k in brain.calls if n == "generate_text"]
        # Free nutzt dieselben Recherche-Regeln wie Paid: 3 structured, 5 Subtopics, max 5 Enrichment-Suchen
        assert len(struct_calls) == 3
        assert len(ask_calls) == 5
        assert len(search_calls) == 5
        assert len(text_calls) == 1
        assert all(
            c["tier"] == "free"
            for c in [*struct_calls, *ask_calls, *search_calls, *text_calls]
        )
        for call in ask_calls:
            assert "Gesamtthema:" not in call["query"]
            assert "zweite query" not in call["query"]
            assert len(call["query"]) <= 135
        repo.close()

    def test_paid_mode_runs_entity_search_wave_filters_unscrapeable_urls_and_batch_extracts(self) -> None:
        repo = SqlResearchRepository(SqliteExecutor(":memory:"))
        repo.initialize_schema()
        job = repo.create_job(
            ResearchRequest(
                topic="Die besten vietnamesischen Restaurants Berlin Mahlsdorf",
                focus_instructions="mit Bewertung, Durchschnittspreis, Adresse und Link",
                depth=ResearchDepth.PAID,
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
                "Sechste Query wird durch Paid-Limit 5 gekappt",
            ],
        )
        gw = BrainResearchGateway(brain=brain)
        report = ResearchOrchestrator(AppSettings(), repo, gw).execute_job(job.id, worker_id="paid-worker")

        assert report is not None
        done_job = repo.get_job(job.id)
        assert done_job is not None
        assert done_job.status == JobStatus.COMPLETED

        struct_calls = [k for n, k in brain.calls if n == "generate_structured"]
        ask_calls = [k for n, k in brain.calls if n == "ask"]
        search_calls = [k for n, k in brain.calls if n == "search"]
        fetch_calls = [k for n, k in brain.calls if n == "fetch_page"]
        text_calls = [k for n, k in brain.calls if n == "generate_text"]

        # Paid: 1 Plan + 1 Gap-Audit + 1 Synthese = 3 structured; 5 Subtopic-Asks;
        # 5 schnelle Einzel-Entitäts-Suchen (0 LLM-Calls); max 3 Detail-Seiten; 1 Batch-Extraktion!
        assert len(struct_calls) == 3
        assert len(ask_calls) == 5
        assert len(search_calls) == 5
        assert len(fetch_calls) == 3
        assert len(text_calls) == 1
        assert all(
            c["tier"] == "paid"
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

    def test_per_run_tier_propagates_across_full_pipeline_and_isolates_runs(self) -> None:
        repo = SqlResearchRepository(SqliteExecutor(":memory:"))
        repo.initialize_schema()

        free_job = repo.create_job(
            ResearchRequest(topic="Festkörperbatterien 2026", depth=ResearchDepth.FREE)
        )
        paid_job = repo.create_job(
            ResearchRequest(
                topic="Beste Tapas Bars Alicante",
                focus_instructions="mit Bewertung, Preis und Adresse",
                depth=ResearchDepth.PAID,
            )
        )

        brain = _FakeBrain(
            subtopic_count=2,
            enrichment_queries=["El Portal Alicante Bewertung Adresse Preise"],
        )
        shared_gw = BrainResearchGateway(brain=brain)
        orchestrator = ResearchOrchestrator(AppSettings(), repo, shared_gw)

        report_free = orchestrator.execute_job(free_job.id, worker_id="batch-worker")
        assert report_free is not None
        free_calls = list(brain.calls)
        assert free_calls
        assert all(k["tier"] == "free" for _, k in free_calls if "tier" in k)
        assert all("allow_paid" not in k for _, k in free_calls)

        brain.calls.clear()
        report_paid = orchestrator.execute_job(paid_job.id, worker_id="batch-worker")
        assert report_paid is not None
        paid_calls = list(brain.calls)
        assert any(n == "search" for n, _ in paid_calls)
        assert any(n == "fetch_page" for n, _ in paid_calls)
        assert any(n == "generate_text" for n, _ in paid_calls)
        assert all(k["tier"] == "paid" for _, k in paid_calls if "tier" in k)
        assert all("allow_paid" not in k for _, k in paid_calls)
        # Auto Maps greift automatisch für das lokale Thema
        assert all(k["use_maps"] is True for n, k in paid_calls if n in {"ask", "search"})
        repo.close()

    def test_cli_worker_executes_pure_ai_brain_and_fails_without_key(self, tmp_path: Path) -> None:
        db_file = tmp_path / "worker_brain.db"
        settings = AppSettings(sqlite_path=str(db_file))
        repo = SqlResearchRepository(SqliteExecutor(str(db_file)))
        repo.initialize_schema()
        job = repo.create_job(
            ResearchRequest(topic="CLI Worker Brain Test", depth=ResearchDepth.FREE)
        )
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
            assert all("allow_paid" not in k for _, k in fake_brain.calls)

        verify_repo = SqlResearchRepository(SqliteExecutor(str(db_file)))
        finished = verify_repo.get_job(job.id)
        assert finished is not None
        assert finished.status == JobStatus.COMPLETED
        verify_repo.close()


class TestAiBrainUiOptionsAndCleanup:
    def test_rules_tab_dissolves_ai_brain_options_and_keeps_only_domain_rule_tabs(
        self, tmp_path: Path
    ) -> None:
        db_file = tmp_path / "ui_rules_clean.db"
        settings = AppSettings(sqlite_path=str(db_file), app_password="")
        repo = SqlResearchRepository(SqliteExecutor(str(db_file)))
        repo.initialize_schema()

        def _entry() -> None:
            from src.ui.app import run_streamlit_app as _run

            _run()

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("src.ui.app.load_app_settings", lambda: settings)
            mp.setattr("src.ui.views.new_research_view.is_ai_brain_configured", lambda: True)
            mp.setattr("src.ui.views.active_jobs_view.JobDispatcher.auto_recover_stale_jobs", lambda *_a, **_kw: 0)

            at = AppTest.from_function(_entry).run()
            assert not at.exception
            assert not any("Routing" in b.label for b in at.button)

            at.button(key="sidebar_nav_rules").click().run()
            assert not at.exception

            tab_labels = [t.label for t in at.tabs]
            assert "🧠 AI-Brain Optionen" not in tab_labels
            for expected in ("✂️ Style & Formats", "✍️ Prompts", "📊 Depth Profiles", "⚙️ Limits & Defaults", "📄 Raw YAML"):
                assert expected in tab_labels

            sb_keys = [getattr(sb, "key", None) for sb in at.selectbox]
            cb_keys = [getattr(cb, "key", None) for cb in at.checkbox]
            assert "ai_brain_maps_mode" not in sb_keys
            assert "ai_brain_allow_paid" not in cb_keys
            assert not any("AI-Brain Optionen" in b.label for b in at.button)

        repo.close()

    def test_new_research_tab_has_no_paid_checkbox_and_respects_offline_and_readonly(
        self, tmp_path: Path
    ) -> None:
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
            mp.setattr("src.ui.views.active_jobs_view.JobDispatcher.auto_recover_stale_jobs", lambda *_a, **_kw: 0)

            at_off = AppTest.from_function(_entry).run()
            assert not at_off.exception
            cb_keys = [getattr(cb, "key", None) for cb in at_off.checkbox]
            assert "new_research_allow_paid" not in cb_keys
            assert "ai_brain_allow_paid" not in cb_keys
            submit_btn = [b for b in at_off.button if "Recherche starten" in b.label][0]
            assert submit_btn.disabled is True

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("src.ui.app.load_app_settings", lambda: settings)
            mp.setattr("src.ui.app.determine_session_role", lambda _s: AuthRole.READONLY)
            mp.setattr("src.ui.app.check_login_gate", lambda _s, _r: True)
            mp.setattr("src.ui.views.active_jobs_view.JobDispatcher.auto_recover_stale_jobs", lambda *_a, **_kw: 0)

            at_ro = AppTest.from_function(_entry).run()
            assert not at_ro.exception
            assert "new_research_allow_paid" not in [getattr(cb, "key", None) for cb in at_ro.checkbox]

        repo.close()

    def test_new_research_fuses_mode_and_hides_paid_and_legacy_badges(
        self, tmp_path: Path
    ) -> None:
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

            # Kein separates AI-Brain-Tier-Dropdown und keine Paid-Checkbox im Neu-Formular
            sb_keys = [getattr(sb, "key", None) for sb in at.selectbox]
            cb_keys = [getattr(cb, "key", None) for cb in at.checkbox]
            assert "new_research_brain_tier" not in sb_keys
            assert "new_research_allow_paid" not in cb_keys
            assert "ai_brain_allow_paid" not in cb_keys

            mode_sb = [sb for sb in at.selectbox if sb.label == "⚡ Modus"][0]
            assert list(mode_sb.options) == ["🆓 Free", "💎 Paid"]
            mode_sb.set_value(ResearchDepth.FREE)

            topic_input = [inp for inp in at.text_input if "Recherche-Thema" in inp.label][0]
            topic_input.set_value("Schnellrecherche im Free-Modus")
            submit_btn = [b for b in at.button if "Recherche starten" in b.label][0]
            submit_btn.click().run()
            assert not at.exception

            jobs = repo.list_jobs(limit=5)
            assert len(jobs) == 1
            assert jobs[0].depth == ResearchDepth.FREE

            # Jobs-Tab zeigt `🆓 Free`, kein `💳 Paid` und keinerlei alte Modell-Badges
            job_captions = " ".join(c.value for c in at.main.caption)
            assert "🤖" not in job_captions
            assert "gemini-" not in job_captions
            assert "🆓 Free" in job_captions
            assert "💳 Paid" not in job_captions

        repo.close()

    def test_regular_run_shows_cost_only_for_paid_in_jobs_reports_and_email(
        self, tmp_path: Path
    ) -> None:
        from src.domain.models import ResearchReport, SourceCitation
        from src.notifications.email_renderer import render_report_email_html

        db_file = tmp_path / "ui_regular_paid_cost.db"
        settings = AppSettings(sqlite_path=str(db_file), app_password="")
        repo = SqlResearchRepository(SqliteExecutor(str(db_file)))
        repo.initialize_schema()

        free_job = repo.create_job(ResearchRequest(topic="Regulärer Free Lauf", depth=ResearchDepth.FREE))
        paid_job = repo.create_job(ResearchRequest(topic="Regulärer Paid Lauf", depth=ResearchDepth.PAID))
        repo.claim_job(free_job.id, "w-free")
        repo.claim_job(paid_job.id, "w-paid")

        free_report = ResearchReport(
            job_id=free_job.id,
            title="Free Ergebnis",
            topic=free_job.topic,
            depth=ResearchDepth.FREE,
            language="de",
            executive_summary="Free Zusammenfassung.",
            content_markdown="## Inhalt\nFree Fakten.",
            citations=[SourceCitation(url="https://example.org/free", title="Free")],
            duration_seconds=12,
            estimated_cost_usd=0.0,
            input_tokens=3000,
            output_tokens=800,
        )
        paid_report = ResearchReport(
            job_id=paid_job.id,
            title="Paid Ergebnis",
            topic=paid_job.topic,
            depth=ResearchDepth.PAID,
            language="de",
            executive_summary="Paid Zusammenfassung.",
            content_markdown="## Inhalt\nPaid Fakten.",
            citations=[SourceCitation(url="https://example.org/paid", title="Paid")],
            duration_seconds=35,
            estimated_cost_usd=0.0215,
            input_tokens=11000,
            output_tokens=2900,
        )
        repo.mark_job_completed(free_job.id, free_report)
        repo.mark_job_completed(paid_job.id, paid_report)

        assert repo.get_report_costs([free_job.id, paid_job.id]) == {
            free_job.id: pytest.approx(0.0),
            paid_job.id: pytest.approx(0.0215),
        }
        assert repo.get_report_costs([]) == {}

        paid_email = render_report_email_html(paid_report)
        free_email = render_report_email_html(free_report)
        assert "Kosten: $0.0215" in paid_email
        assert "Kosten:" not in free_email
        assert "$0.00" not in free_email

        def _entry() -> None:
            from src.ui.app import run_streamlit_app as _run

            _run()

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("src.ui.app.load_app_settings", lambda: settings)
            mp.setattr("src.ui.views.new_research_view.is_ai_brain_configured", lambda: True)
            mp.setattr("src.ui.views.active_jobs_view.JobDispatcher.auto_recover_stale_jobs", lambda *_a, **_kw: 0)

            at = AppTest.from_function(_entry).run()
            assert not at.exception

            # Jobs-Tab History: Kosten nur beim Paid-Job, kein $0-Bloat beim Free-Job
            at.button(key="sidebar_nav_jobs").click().run()
            assert not at.exception
            job_captions = " ".join(c.value for c in at.main.caption)
            assert "$0.0215" in job_captions
            assert "$0.00" not in job_captions

            # Reports-Tab: Paid-Bericht zeigt Kosten-Pill
            at.query_params["job_id"] = paid_job.id
            at.button(key="sidebar_nav_reports").click().run()
            assert not at.exception
            paid_md = " ".join(m.value for m in at.main.markdown)
            assert "💵 $0.0215" in paid_md

            # Reports-Tab: Free-Bericht zeigt keine $0-Kosten-Pill
            at_free = AppTest.from_function(_entry)
            at_free.query_params["tab"] = "reports"
            at_free.query_params["job_id"] = free_job.id
            at_free.run()
            assert not at_free.exception
            free_md = " ".join(m.value for m in at_free.main.markdown)
            assert "💵" not in free_md
            assert "$0.00" not in free_md

        repo.close()
