"""Tests für knackige Berichte, Knappe-Liste-Modus, editierbare Fachlogik & Web-App-Editor."""

from __future__ import annotations

from pathlib import Path
from typing import TypeVar

import pytest
from pydantic import BaseModel
from src.config.domain_loader import (
    compute_config_overrides,
    dump_domain_config_yaml,
    load_default_domain_config,
    merge_domain_config,
    render_prompt_template,
)
from src.config.settings import AppSettings
from src.domain.domain_config import DepthProfileConfig
from src.domain.enums import ResearchDepth
from src.domain.exceptions import InputValidationError, LLMProviderError
from src.domain.models import DepthProfile, ResearchJob, ResearchRequest, SourceCitation
from src.research.brain_gateway import GroundedGeneration
from src.research.orchestrator import ResearchOrchestrator
from src.research.planner import resolve_max_subtopics, resolve_min_subtopics
from src.security.config_validator import (
    parse_and_validate_domain_yaml,
    validate_domain_config_payload,
)
from src.storage.executor import SqliteExecutor
from src.storage.repository import SqlResearchRepository
from streamlit.testing.v1 import AppTest

ModelT = TypeVar("ModelT", bound=BaseModel)


class _RecordingConciseLLM:
    """Zeichnet alle übergebenen Prompts auf und liefert eine knackige Synthese."""

    def __init__(self, fail_synthesis: bool = False) -> None:
        self.prompts: list[str] = []
        self.system_instructions: list[str] = []
        self.fail_synthesis = fail_synthesis

    def generate_structured(
        self,
        prompt: str,
        system_instruction: str,
        schema_cls: type[ModelT],
    ) -> ModelT:
        self.prompts.append(prompt)
        self.system_instructions.append(system_instruction)
        fields = schema_cls.model_fields

        if "subtopics" in fields:
            return schema_cls.model_validate(
                {
                    "normalized_title": "Top 3 Badeseen in Bayern",
                    "objective_summary": "Knappe Liste der besten Seen.",
                    "subtopics": [
                        {"title": "Oberbayern", "guiding_question": "Q1", "search_queries": ["q1"]},
                        {"title": "Allgäu", "guiding_question": "Q2", "search_queries": ["q2"]},
                        {"title": "Franken", "guiding_question": "Q3", "search_queries": ["q3"]},
                        {"title": "Niederbayern", "guiding_question": "Q4", "search_queries": ["q4"]},
                    ],
                }
            )
        if "enrichment_queries" in fields:
            return schema_cls.model_validate(
                {"missing_details_summary": "", "enrichment_queries": []}
            )
        if self.fail_synthesis:
            raise LLMProviderError("429 quota exceeded")
        return schema_cls.model_validate(
            {
                "report_title": "Top 3 Badeseen in Bayern",
                "executive_summary": "Drei kristallklare Seen ragen heraus.",
                "key_takeaways": ["Walchensee führend bei Sichttiefe"],
                "body_markdown": (
                    "# Doppelter Titel der entfernt wird\n"
                    "- **Walchensee**: Kristallklar, 20 °C ([BayernTourismus](https://example.com/walchensee))\n"
                    "- **Eibsee**: Zugspitz-Panorama, Top-Wasserqualität\n"
                    "- **Starnberger See**: S-Bahn-Anschluss ab München"
                ),
            }
        )

    def generate_grounded(
        self,
        prompt: str,
        system_instruction: str,
    ) -> GroundedGeneration:
        self.prompts.append(prompt)
        self.system_instructions.append(system_instruction)
        return GroundedGeneration(
            text="- **Walchensee**: Kristallklar ([BayernTourismus](https://example.com/walchensee))",
            citations=[SourceCitation(url="https://example.com/walchensee", title="BayernTourismus")],
        )


class TestConciseReportsAndListMode:
    def test_natural_language_short_list_caps_subtopics_and_omits_verbose_wrappers(self) -> None:
        repo = SqlResearchRepository(SqliteExecutor(":memory:"))
        repo.initialize_schema()
        llm = _RecordingConciseLLM()

        job = repo.create_job(
            ResearchRequest(
                topic="Beste Badeseen in Bayern",
                focus_instructions="Bitte wirklich nur eine knappe Liste ohne langes Gelaber!",
                depth=ResearchDepth.PAID,
                report_format="compact",
            )
        )
        cfg = repo.get_domain_config()
        profile = cfg.get_depth_profile(ResearchDepth.PAID)
        assert resolve_max_subtopics(job, profile, cfg) == 2

        report = ResearchOrchestrator(AppSettings(), repo, llm).execute_job(job.id)
        assert report is not None
        cp = repo.load_checkpoint(job.id)
        assert cp.plan is not None
        assert len(cp.plan.subtopics) == 2

        # Fokus-Vorgaben wurden an Planer, Investigator (via system_instruction) und Synthesizer übergeben
        combined_contexts = [f"{p}\n{s}" for p, s in zip(llm.prompts, llm.system_instructions, strict=True)]
        assert all("nur eine knappe Liste" in ctx for ctx in combined_contexts)

        assert "## Executive Summary" not in report.content_markdown
        assert "Doppelter Titel" not in report.content_markdown
        assert report.content_markdown.startswith("# Top 3 Badeseen in Bayern")
        assert "- **Walchensee**" in report.content_markdown
        repo.close()

    def test_list_mode_fallback_on_429_still_produces_clean_bullet_list(self) -> None:
        repo = SqlResearchRepository(SqliteExecutor(":memory:"))
        repo.initialize_schema()
        llm = _RecordingConciseLLM(fail_synthesis=True)

        job = repo.create_job(
            ResearchRequest(
                topic="Top 3 Badeseen – kurze Liste",
                depth=ResearchDepth.FREE,
                report_format="list",
            )
        )
        report = ResearchOrchestrator(AppSettings(), repo, llm).execute_job(job.id)
        assert report is not None
        assert "## 1." not in report.content_markdown
        assert "- **Walchensee**" in report.content_markdown
        repo.close()


class TestEditableDomainConfigPersistenceAndSecurity:
    def test_persists_overrides_as_diff_drives_orchestrator_and_resets_cleanly(self) -> None:
        repo = SqlResearchRepository(SqliteExecutor(":memory:"))
        repo.initialize_schema()
        assert repo.has_custom_domain_config() is False

        default_cfg = repo.get_domain_config()
        custom_style = default_cfg.style.model_copy(
            update={"sources_heading_de": "## Meine Custom-Quellen", "include_sources_section": True}
        )
        custom_prompts = default_cfg.prompts.model_copy(
            update={
                "synthesizer_system_prompt": default_cfg.prompts.synthesizer_system_prompt
                + "\nCUSTOM_MARKER_PROMPT_XYZ"
            }
        )
        edited = default_cfg.model_copy(update={"style": custom_style, "prompts": custom_prompts})
        diff = compute_config_overrides(default_cfg, edited)
        assert set(diff.keys()) == {"style", "prompts"}

        repo.save_domain_config(edited)
        assert repo.has_custom_domain_config() is True
        assert repo.get_domain_config().style.sources_heading_de == "## Meine Custom-Quellen"

        llm = _RecordingConciseLLM()
        job = repo.create_job(ResearchRequest(topic="Test Custom Fachlogik", depth=ResearchDepth.FREE))
        report = ResearchOrchestrator(AppSettings(), repo, llm).execute_job(job.id)
        assert report is not None
        assert "## Meine Custom-Quellen" in report.content_markdown
        assert any("CUSTOM_MARKER_PROMPT_XYZ" in s for s in llm.system_instructions)

        reset_cfg = repo.reset_domain_config()
        assert repo.has_custom_domain_config() is False
        assert reset_cfg.style.sources_heading_de == "## Quellen"
        repo.close()

    def test_safe_prompt_rendering_prevents_format_string_injection(self) -> None:
        tpl = 'Thema: {topic} | Literal JSON: {"a": 1} | Attack: {topic.__class__} | Unknown: {missing_var}'
        rendered = render_prompt_template(tpl, {"topic": "Batterien"})
        assert rendered == 'Thema: Batterien | Literal JSON: {"a": 1} | Attack: {topic.__class__} | Unknown: {missing_var}'

    def test_validator_blocks_out_of_range_limits_and_oversized_yaml(self) -> None:
        base = load_default_domain_config().model_dump(mode="json")
        bad_limits = dict(base, limits={**base["limits"], "max_finding_chars_in_synthesis": 999_999})
        with pytest.raises(InputValidationError):
            validate_domain_config_payload(bad_limits)

        with pytest.raises(InputValidationError):
            parse_and_validate_domain_yaml("a: " + ("x" * 120_000))


def test_depth_profiles_scale_cleanly_for_free_and_paid() -> None:
    cfg = load_default_domain_config()
    assert list(ResearchDepth) == [ResearchDepth.FREE, ResearchDepth.PAID]
    assert cfg.default_depth == ResearchDepth.FREE
    assert cfg.report_formats["compact"].label == "⚡ Compact"
    assert "model_routing" not in dump_domain_config_yaml(cfg)
    assert "available_models" not in dump_domain_config_yaml(cfg)
    assert "single_pass" not in DepthProfile.__dataclass_fields__
    assert "followup_rounds" not in DepthProfileConfig.model_fields

    free = cfg.get_depth_profile(ResearchDepth.FREE)
    paid = cfg.get_depth_profile(ResearchDepth.PAID)

    assert free.label == "🆓 Free"
    assert paid.label == "💎 Paid"
    assert free.subtopic_count == paid.subtopic_count == 5
    assert free.target_word_range == paid.target_word_range
    assert free.max_subtopic_bullets == paid.max_subtopic_bullets == 8
    assert free.parallel_subtopics == paid.parallel_subtopics == 3
    assert free.max_enrichment_queries == paid.max_enrichment_queries == 5
    assert free.enable_deep_baseline is False
    assert paid.enable_deep_baseline is False
    assert free.deep_detail_mode is False
    assert paid.deep_detail_mode is False

    unified = merge_domain_config(
        cfg,
        {
            "depth_profiles": {
                "free": {"label": "🆓 Custom Free", "subtopic_count": 3, "max_enrichment_queries": 1},
                "paid": {"label": "💎 Custom Paid", "subtopic_count": 6, "max_enrichment_queries": 7},
            }
        },
    )
    u_free = unified.get_depth_profile(ResearchDepth.FREE)
    u_paid = unified.get_depth_profile(ResearchDepth.PAID)
    assert u_free.label == "🆓 Custom Free"
    assert u_paid.label == "💎 Custom Paid"
    assert u_free.subtopic_count == u_paid.subtopic_count == 6
    assert u_free.max_enrichment_queries == u_paid.max_enrichment_queries == 7

    for depth, expected_min, expected_max in (
        (ResearchDepth.FREE, 4, 5),
        (ResearchDepth.PAID, 4, 5),
    ):
        job = ResearchJob(id=f"j_{depth.value}", topic="QKD", depth=depth, report_format="compact", language="de")
        prof = cfg.get_depth_profile(depth)
        max_st = resolve_max_subtopics(job, prof, cfg)
        min_st = resolve_min_subtopics(job, prof, cfg, max_st)
        assert (min_st, max_st) == (expected_min, expected_max)


def test_web_app_rules_tab_saves_resets_and_recovers_stale_jobs(tmp_path: Path) -> None:
    from datetime import UTC, datetime, timedelta

    db_file = tmp_path / "ui_rules_test.db"
    settings = AppSettings(sqlite_path=str(db_file), app_password="", email_to="fest.definiert@example.com")
    executor = SqliteExecutor(str(db_file))
    repo = SqlResearchRepository(executor)
    repo.initialize_schema()

    stale_job = repo.create_job(ResearchRequest(topic="Verwaister Paid-Job", depth=ResearchDepth.PAID))
    assert repo.claim_job(stale_job.id, worker_id="dead-worker") is True
    old_hb = (datetime.now(UTC) - timedelta(minutes=10)).isoformat()
    executor.execute("UPDATE research_jobs SET heartbeat_at = ? WHERE id = ?", (old_hb, stale_job.id))

    dispatched: list[tuple[str, ResearchDepth | None]] = []

    def _entry() -> None:
        from src.ui.app import run_streamlit_app as _run

        _run()

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("src.ui.app.load_app_settings", lambda: settings)
        mp.setattr("src.ui.views.new_research_view.is_ai_brain_configured", lambda: True)
        mp.setattr("src.ui.views.active_jobs_view.JobDispatcher.auto_recover_stale_jobs", lambda *_a, **_kw: 0)
        mp.setattr(
            "src.ui.views.recovery_panel.JobDispatcher.dispatch",
            lambda _self, job_id, depth=None: dispatched.append((job_id, depth)) or "Mock",
        )

        at = AppTest.from_function(_entry).run()
        assert not at.exception
        assert [t.label for t in at.tabs] == ["🚀 Neu", "⏳ Jobs", "📚 Reports", "🧪 Test", "🎛️ Rules"]
        assert len([i for i in at.text_input if "E-Mail" in i.label]) == 0

        depth_box = [sb for sb in at.selectbox if sb.label == "⚡ Modus"][0]
        assert list(depth_box.options) == ["🆓 Free", "💎 Paid"]

        at.button(key="sidebar_nav_rules").click().run()
        assert not at.exception
        for exp in at.expander:
            assert exp.proto.expanded is False

        src_input = [inp for inp in at.text_input if inp.label == "Quellen-Überschrift (DE)"][0]
        src_input.set_value("## Kurzquellen")
        save_btn = [b for b in at.button if "Stilregeln & Berichtsformate speichern" in b.label][0]
        save_btn.click().run()
        assert not at.exception
        assert repo.has_custom_domain_config() is True
        assert repo.get_domain_config().style.sources_heading_de == "## Kurzquellen"

        reset_btn = [b for b in at.button if "Auf Standard zurücksetzen" in b.label][0]
        reset_btn.click().run()
        assert not at.exception
        assert repo.has_custom_domain_config() is False

        at.button(key="btn_recover_stale_jobs").click().run()
        assert not at.exception
        assert dispatched == [(stale_job.id, ResearchDepth.PAID)]

    repo.close()


def test_load_default_domain_config_invalidates_cache_when_yaml_changes(tmp_path: Path) -> None:
    import os

    src_yaml = Path("config/settings.yaml").read_text(encoding="utf-8")
    temp_yaml = tmp_path / "settings.yaml"
    temp_yaml.write_text(src_yaml, encoding="utf-8")

    cfg_before = load_default_domain_config(temp_yaml)
    assert cfg_before.get_depth_profile(ResearchDepth.FREE).label == "🆓 Free"

    updated_yaml = src_yaml.replace('label: "🆓 Free"', 'label: "🆓 Free Reloaded"')
    temp_yaml.write_text(updated_yaml, encoding="utf-8")
    stat = temp_yaml.stat()
    os.utime(temp_yaml, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))

    cfg_after = load_default_domain_config(temp_yaml)
    assert cfg_after.get_depth_profile(ResearchDepth.FREE).label == "🆓 Free Reloaded"


def test_updated_synthesis_limits_and_fact_enricher_url_markers() -> None:
    from src.research.fact_enricher import _is_scrapeable_detail_url, _score_detail_url

    cfg = load_default_domain_config()
    assert cfg.limits.max_finding_chars_in_synthesis == 4500
    assert "Grounding" in cfg.prompts.investigator_system_prompt
    assert "Top-X" in cfg.prompts.gap_audit_user_prompt

    assert _is_scrapeable_detail_url("https://vertexaisearch.cloud.google.com/grounding-api-redirect/xyz") is False
    assert _is_scrapeable_detail_url("https://coolibri.de/restaurant/haki/") is True
    coolibri_cite = SourceCitation(url="https://coolibri.de/restaurant/haki/", title="HAKI", snippet="4,7 Sterne")
    assert _score_detail_url(coolibri_cite)[0] == 1

