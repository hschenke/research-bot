"""Tests für 3-Modi-Benchmark-Persistenz, Vergleichslogik, Launcher und Streamlit-UI."""

from __future__ import annotations

from pathlib import Path
from typing import TypeVar

import pytest
from pydantic import BaseModel
from src.config.settings import AppSettings
from src.domain.benchmark_models import (
    BENCHMARK_DEPTHS,
    BenchmarkVerdict,
    ModeEvaluationItem,
    parse_benchmark_verdict,
)
from src.domain.enums import JobStatus, ResearchDepth
from src.domain.exceptions import DispatchError
from src.domain.models import ResearchReport, ResearchRequest, SourceCitation
from src.research.benchmark_launcher import (
    delete_benchmark_run_and_jobs,
    launch_three_mode_benchmark,
)
from src.research.mode_comparator import (
    build_comparison_summary,
    compute_mode_metrics,
    evaluate_benchmark_with_ai_brain,
)
from src.storage.executor import SqliteExecutor
from src.storage.repository import SqlResearchRepository
from streamlit.testing.v1 import AppTest

ModelT = TypeVar("ModelT", bound=BaseModel)


class _FakeVerdictGateway:
    """Mock-Gateway für strukturierte AI-Brain Vergleichsurteile."""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    def generate_structured(
        self,
        prompt: str,
        system_instruction: str,
        schema_cls: type[ModelT],
    ) -> ModelT:
        _ = system_instruction
        self.prompts.append(prompt)
        verdict = BenchmarkVerdict(
            headline="Deep liefert die höchste Faktendichte, Standard das beste Verhältnis.",
            recommended_mode="standard",
            executive_comparison="Standard deckt fast alle Kernfakten in einem Drittel der Zeit von Deep ab.",
            key_differences=[
                "Fast nennt 3 Einträge ohne Preisspannen.",
                "Standard ergänzt Preise in EUR und Bewertungen.",
                "Deep prüft zusätzliche Primärquellen und Öffnungszeiten.",
            ],
            mode_evaluations=[
                ModeEvaluationItem(
                    depth="fast",
                    score=7,
                    strengths=["Sehr schnelle Antwortzeit", "Kompakte Übersicht"],
                    weaknesses=["Weniger Preisdetails"],
                    best_use_case="Schneller Erstüberblick",
                ),
                ModeEvaluationItem(
                    depth="standard",
                    score=9,
                    strengths=["Ausgewogene Detailtiefe", "Gute Quellenbreite"],
                    weaknesses=["Etwas längere Laufzeit als Fast"],
                    best_use_case="Alltägliche Kauf- und Ortsentscheidungen",
                ),
                ModeEvaluationItem(
                    depth="deep",
                    score=9,
                    strengths=["Höchste Quellenabdeckung", "Sehr präzise Zahlen"],
                    weaknesses=["Deutlich höhere Laufzeit"],
                    best_use_case="Gründliche Fachanalysen",
                ),
            ],
        )
        return schema_cls.model_validate(verdict.model_dump())


def _sample_report(
    job_id: str,
    depth: ResearchDepth,
    *,
    duration: int,
    markdown: str,
    urls: list[str],
) -> ResearchReport:
    return ResearchReport(
        job_id=job_id,
        title=f"Test Report {depth.value}",
        topic="Beste Badeseen in Bayern",
        depth=depth,
        language="de",
        executive_summary=f"Kurzfazit für {depth.value}.",
        key_takeaways=["Fakt 1", "Fakt 2"],
        content_markdown=markdown,
        citations=[SourceCitation(url=u, title=f"Quelle {i}") for i, u in enumerate(urls, start=1)],
        duration_seconds=duration,
    )


def test_benchmark_store_crud_and_verdict_persistence() -> None:
    repo = SqlResearchRepository(SqliteExecutor(":memory:"))
    repo.initialize_schema()

    run = repo.create_benchmark_run(
        topic="Top Kaffeeröstereien Berlin",
        focus_instructions="Preise und Bewertungen",
        report_format="compact",
        language="de",
        fast_job_id="j_fast",
        standard_job_id="j_std",
        deep_job_id="j_deep",
    )
    loaded = repo.get_benchmark_run(run.id)
    assert loaded is not None
    assert loaded.topic == "Top Kaffeeröstereien Berlin"
    assert loaded.job_id_for_depth(ResearchDepth.DEEP) == "j_deep"
    assert len(repo.list_benchmark_runs()) == 1

    verdict = BenchmarkVerdict(
        headline="Standard gewinnt",
        recommended_mode="standard",
        executive_comparison="Klarer Sieger beim Kosten-Nutzen-Verhältnis.",
        key_differences=["Mehr Preise in Standard"],
        mode_evaluations=[
            ModeEvaluationItem(depth="fast", score=6, strengths=["Schnell"], weaknesses=["Knapp"], best_use_case="Kurzcheck"),
            ModeEvaluationItem(depth="standard", score=9, strengths=["Präzise"], weaknesses=["Mittel"], best_use_case="Alltag"),
            ModeEvaluationItem(depth="deep", score=9, strengths=["Tief"], weaknesses=["Langsam"], best_use_case="Analyse"),
        ],
    )
    repo.save_benchmark_verdict(run.id, verdict)
    reloaded = repo.get_benchmark_run(run.id)
    assert reloaded is not None
    parsed = parse_benchmark_verdict(reloaded.ai_verdict_json)
    assert parsed is not None
    assert parsed.recommended_mode == "standard"

    assert repo.delete_benchmark_run(run.id) is True
    assert repo.get_benchmark_run(run.id) is None
    repo.close()


def test_mode_comparator_computes_metrics_domains_and_winners() -> None:
    repo = SqlResearchRepository(SqliteExecutor(":memory:"))
    repo.initialize_schema()

    jobs = {
        d: repo.create_job(ResearchRequest(topic="Badeseen Bayern", depth=d))
        for d in BENCHMARK_DEPTHS
    }
    for d, job in jobs.items():
        repo.claim_job(job.id, worker_id=f"w-{d.value}")

    fast_md = (
        "## Übersicht\n\n| See | Bewertung | Preis |\n| --- | --- | --- |\n"
        "| [Tegernsee](https://tegernsee.de) | 4,7 ★ | 5 € |\n"
    )
    std_md = (
        "## Vergleich\n\n| See | Bewertung | Preis |\n| --- | --- | --- |\n"
        "| [Tegernsee](https://tegernsee.de) | 4,7 ★ | 5 € |\n"
        "| [Walchensee](https://walchensee.de) | 4,8 ★ | 0 € |\n\n"
        "## Details\nMehr Informationen und 25 km Anfahrt.\n"
    )
    deep_md = (
        "## Vollanalyse\n\n| See | Bewertung | Preis |\n| --- | --- | --- |\n"
        "| [Tegernsee](https://tegernsee.de) | 4,7 ★ | 5 € |\n"
        "| [Walchensee](https://walchensee.de) | 4,8 ★ | 0 € |\n"
        "| [Eibsee](https://eibsee.de) | 4,9 ★ | 8 € |\n\n"
        "## Wasserqualität\n99 % Reinheit und 12 m Sichttiefe.\n## Anreise\nParkgebühr 8 €.\n"
    )

    reports = {
        ResearchDepth.FAST: _sample_report(
            jobs[ResearchDepth.FAST].id,
            ResearchDepth.FAST,
            duration=12,
            markdown=fast_md,
            urls=["https://www.tegernsee.de/info"],
        ),
        ResearchDepth.STANDARD: _sample_report(
            jobs[ResearchDepth.STANDARD].id,
            ResearchDepth.STANDARD,
            duration=34,
            markdown=std_md,
            urls=["https://tegernsee.de/bad", "https://walchensee.de"],
        ),
        ResearchDepth.DEEP: _sample_report(
            jobs[ResearchDepth.DEEP].id,
            ResearchDepth.DEEP,
            duration=85,
            markdown=deep_md,
            urls=["https://tegernsee.de/test", "https://eibsee.de", "https://adac.de/seen"],
        ),
    }
    for d, rep in reports.items():
        repo.mark_job_completed(jobs[d].id, rep)

    refreshed_jobs = {d: repo.get_job(jobs[d].id) for d in BENCHMARK_DEPTHS}
    m_deep = compute_mode_metrics(ResearchDepth.DEEP, refreshed_jobs[ResearchDepth.DEEP], reports[ResearchDepth.DEEP])
    assert m_deep.table_count == 1
    assert m_deep.table_row_count == 3
    assert m_deep.numeric_fact_count >= 5
    assert m_deep.unique_domain_count == 3

    summary = build_comparison_summary(refreshed_jobs, reports)
    assert summary.all_completed is True
    assert summary.any_active is False
    assert summary.fastest_depth == ResearchDepth.FAST
    assert summary.most_sources_depth == ResearchDepth.DEEP
    assert summary.most_detailed_depth == ResearchDepth.DEEP
    assert summary.shared_domains == ["tegernsee.de"]
    assert summary.unique_domains_by_depth[ResearchDepth.STANDARD] == ["walchensee.de"]
    assert summary.unique_domains_by_depth[ResearchDepth.DEEP] == ["eibsee.de", "adac.de"]

    run = repo.create_benchmark_run(
        topic="Badeseen Bayern",
        focus_instructions="",
        report_format="compact",
        language="de",
        fast_job_id=jobs[ResearchDepth.FAST].id,
        standard_job_id=jobs[ResearchDepth.STANDARD].id,
        deep_job_id=jobs[ResearchDepth.DEEP].id,
    )
    gw = _FakeVerdictGateway()
    verdict = evaluate_benchmark_with_ai_brain(run, reports, summary, gateway=gw)
    assert verdict.recommended_mode == "standard"
    assert len(verdict.mode_evaluations) == 3
    assert "MODUS: deep" in gw.prompts[0]
    repo.close()


def test_benchmark_launcher_creates_three_jobs_and_handles_partial_dispatch_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = SqlResearchRepository(SqliteExecutor(":memory:"))
    repo.initialize_schema()
    dispatched: list[tuple[str, ResearchDepth | None]] = []

    def _fake_dispatch(_self: object, job_id: str, depth: ResearchDepth | None = None) -> str:
        dispatched.append((job_id, depth))
        if depth == ResearchDepth.DEEP:
            raise DispatchError("GitHub Token fehlt")
        return "OK"

    monkeypatch.setattr("src.research.benchmark_launcher.JobDispatcher.dispatch", _fake_dispatch)

    run, warnings = launch_three_mode_benchmark(
        settings=AppSettings(),
        repository=repo,
        topic="Test Thema 3 Modi",
        focus_instructions="Fokus auf Preise",
        report_format="compact",
        language="de",
    )

    assert len(dispatched) == 3
    assert [d for _, d in dispatched] == [ResearchDepth.FAST, ResearchDepth.STANDARD, ResearchDepth.DEEP]
    assert len(warnings) == 1
    assert "deep" in warnings[0]

    for depth in BENCHMARK_DEPTHS:
        job = repo.get_job(run.job_id_for_depth(depth))
        assert job is not None
        assert job.depth == depth
        assert job.status == JobStatus.QUEUED

    monkeypatch.setattr(
        "src.research.benchmark_launcher.JobDispatcher.stop_job_execution",
        lambda *_a, **_kw: None,
    )
    delete_benchmark_run_and_jobs(run, repo, AppSettings())
    assert repo.get_benchmark_run(run.id) is None
    assert repo.get_job(run.fast_job_id) is None
    repo.close()


def test_benchmark_ui_launch_comparison_verdict_and_xss_safety(tmp_path: Path) -> None:
    db_file = tmp_path / "ui_benchmark_test.db"
    settings = AppSettings(sqlite_path=str(db_file), app_password="")
    repo = SqlResearchRepository(SqliteExecutor(str(db_file)))
    repo.initialize_schema()

    def _entry() -> None:
        from src.ui.app import run_streamlit_app as _run

        _run()

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("src.ui.app.load_app_settings", lambda: settings)
        mp.setattr("src.ui.views.new_research_view.is_ai_brain_configured", lambda: True)
        mp.setattr("src.ui.views.benchmark_view.is_ai_brain_configured", lambda: True)
        mp.setattr("src.ui.views.active_jobs_view.JobDispatcher.auto_recover_stale_jobs", lambda *_a, **_kw: 0)
        mp.setattr("src.ui.views.benchmark_view.JobDispatcher.auto_recover_stale_jobs", lambda *_a, **_kw: 0)
        mp.setattr(
            "src.research.benchmark_launcher.JobDispatcher.dispatch",
            lambda *_a, **_kw: "OK",
        )

        at = AppTest.from_function(_entry).run()
        assert not at.exception
        at.button(key="sidebar_nav_benchmark").click().run()
        assert not at.exception
        assert at.session_state["main_navigation_tab"] == "🧪 Test"

        topic_input = [inp for inp in at.text_input if "Test-Thema" in inp.label][0]
        topic_input.set_value("<script>alert(1)</script> Beste Cafés")
        launch_btn = [btn for btn in at.button if "Alle 3 Modi starten" in btn.label][0]
        launch_btn.click().run()
        assert not at.exception

        runs = repo.list_benchmark_runs()
        assert len(runs) == 1
        run = runs[0]

        for idx, depth in enumerate(BENCHMARK_DEPTHS, start=1):
            jid = run.job_id_for_depth(depth)
            repo.claim_job(jid, worker_id=f"w-{depth.value}")
            repo.mark_job_completed(
                jid,
                _sample_report(
                    jid,
                    depth,
                    duration=idx * 15,
                    markdown=(
                        "## Vergleich\n\n| Café | Bewertung | Preis |\n| --- | --- | --- |\n"
                        "| [Bonanza](https://bonanza.de) | 4,8 ★ | 4 € |\n"
                    ),
                    urls=[f"https://example-{depth.value}.de/cafe", "https://bonanza.de"],
                ),
            )

        mp.setattr(
            "src.ui.views.benchmark_view.evaluate_benchmark_with_ai_brain",
            lambda _run, _reps, _sum: _FakeVerdictGateway().generate_structured("", "", BenchmarkVerdict),
        )

        at = AppTest.from_function(_entry).run()
        at.button(key="sidebar_nav_benchmark").click().run()
        assert not at.exception

        rendered_html = " ".join(m.value for m in at.main.markdown)
        assert "<script>alert(1)</script>" not in rendered_html
        assert "AI-Brain Modus-Vergleich" in rendered_html
        assert "Kennzahlen im Direktvergleich" in rendered_html

        judge_btn = at.button(key=f"bm_judge_{run.id}")
        judge_btn.click().run()
        assert not at.exception

        updated_run = repo.get_benchmark_run(run.id)
        assert updated_run is not None
        assert parse_benchmark_verdict(updated_run.ai_verdict_json) is not None
        assert any("AI-Brain Qualitätsurteil" in m.value for m in at.main.markdown)

    repo.close()


def test_benchmark_ui_readonly_hides_launch_and_delete_controls(tmp_path: Path) -> None:
    from src.security.auth import generate_readonly_token

    db_file = tmp_path / "ui_benchmark_ro_test.db"
    settings = AppSettings(sqlite_path=str(db_file), app_password="secret")
    repo = SqlResearchRepository(SqliteExecutor(str(db_file)))
    repo.initialize_schema()

    def _entry() -> None:
        from src.ui.app import run_streamlit_app as _run

        _run()

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("src.ui.app.load_app_settings", lambda: settings)
        mp.setattr("src.ui.views.benchmark_view.is_ai_brain_configured", lambda: True)
        mp.setattr("src.ui.views.active_jobs_view.JobDispatcher.auto_recover_stale_jobs", lambda *_a, **_kw: 0)

        at = AppTest.from_function(_entry)
        at.query_params["auth"] = generate_readonly_token("secret")
        at.run()
        assert not at.exception
        at.button(key="sidebar_nav_benchmark").click().run()
        assert not at.exception
        assert not any("Alle 3 Modi starten" in b.label for b in at.button)

    repo.close()
