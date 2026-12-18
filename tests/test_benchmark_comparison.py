"""Tests für 2-Modi-Benchmark-Persistenz (`Free` vs. `Paid`), Vergleichslogik, Launcher und Streamlit-UI."""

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
    launch_two_mode_benchmark,
)
from src.research.mode_comparator import (
    build_comparison_summary,
    compute_mode_metrics,
    evaluate_benchmark_with_ai_brain,
    format_cost_usd,
    format_token_pair,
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
            headline="Paid liefert die höchste Faktendichte, Free den kostenlosen Schnellüberblick.",
            recommended_mode="paid",
            executive_comparison="Paid ergänzt Preise und zusätzliche Primärquellen, während Free bei $0 bleibt.",
            key_differences=[
                "Free nennt Kernfakten komplett kostenfrei.",
                "Paid ergänzt zusätzliche Preise in EUR und Bewertungen.",
            ],
            mode_evaluations=[
                ModeEvaluationItem(
                    depth="free",
                    score=7,
                    strengths=["Strikt $0 Free-Only", "Kompakte Übersicht"],
                    weaknesses=["Weniger Preisdetails"],
                    best_use_case="Kostenloser Erstüberblick",
                ),
                ModeEvaluationItem(
                    depth="paid",
                    score=9,
                    strengths=["Höhere Quellenabdeckung", "Präzise Zahlen & Preise"],
                    weaknesses=["Verbraucht Paid-Budget"],
                    best_use_case="Gründliche Kauf- und Ortsentscheidungen",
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
    estimated_cost_usd: float | None = None,
    input_tokens: int = 0,
    output_tokens: int = 0,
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
        estimated_cost_usd=estimated_cost_usd,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )


def test_benchmark_store_crud_and_verdict_persistence() -> None:
    repo = SqlResearchRepository(SqliteExecutor(":memory:"))
    repo.initialize_schema()

    run = repo.create_benchmark_run(
        topic="Top Kaffeeröstereien Berlin",
        focus_instructions="Preise und Bewertungen",
        report_format="compact",
        language="de",
        free_job_id="j_free",
        paid_job_id="j_paid",
    )
    loaded = repo.get_benchmark_run(run.id)
    assert loaded is not None
    assert loaded.topic == "Top Kaffeeröstereien Berlin"
    assert loaded.job_id_for_depth(ResearchDepth.FREE) == "j_free"
    assert loaded.job_id_for_depth(ResearchDepth.PAID) == "j_paid"
    assert len(repo.list_benchmark_runs()) == 1

    verdict = BenchmarkVerdict(
        headline="Paid gewinnt",
        recommended_mode="paid",
        executive_comparison="Klarer Sieger bei Detailtiefe und Quellenbreite.",
        key_differences=["Mehr Preise in Paid"],
        mode_evaluations=[
            ModeEvaluationItem(depth="free", score=7, strengths=["$0 Free"], weaknesses=["Knapper"], best_use_case="Kurzcheck"),
            ModeEvaluationItem(depth="paid", score=9, strengths=["Präzise"], weaknesses=["Paid-Budget"], best_use_case="Alltag & Analyse"),
        ],
    )
    repo.save_benchmark_verdict(run.id, verdict)
    reloaded = repo.get_benchmark_run(run.id)
    assert reloaded is not None
    parsed = parse_benchmark_verdict(reloaded.ai_verdict_json)
    assert parsed is not None
    assert parsed.recommended_mode == "paid"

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

    free_md = (
        "## Übersicht\n\n| See | Bewertung | Preis |\n| --- | --- | --- |\n"
        "| [Tegernsee](https://tegernsee.de) | 4,7 ★ | 5 € |\n"
    )
    paid_md = (
        "## Vollanalyse\n\n| See | Bewertung | Preis |\n| --- | --- | --- |\n"
        "| [Tegernsee](https://tegernsee.de) | 4,7 ★ | 5 € |\n"
        "| [Walchensee](https://walchensee.de) | 4,8 ★ | 0 € |\n"
        "| [Eibsee](https://eibsee.de) | 4,9 ★ | 8 € |\n\n"
        "## Wasserqualität\n99 % Reinheit und 12 m Sichttiefe.\n## Anreise\nParkgebühr 8 €.\n"
    )

    reports = {
        ResearchDepth.FREE: _sample_report(
            jobs[ResearchDepth.FREE].id,
            ResearchDepth.FREE,
            duration=12,
            markdown=free_md,
            urls=["https://www.tegernsee.de/info", "https://bayern.de/seen"],
            estimated_cost_usd=0.0,
            input_tokens=4200,
            output_tokens=1100,
        ),
        ResearchDepth.PAID: _sample_report(
            jobs[ResearchDepth.PAID].id,
            ResearchDepth.PAID,
            duration=34,
            markdown=paid_md,
            urls=["https://tegernsee.de/test", "https://eibsee.de", "https://adac.de/seen"],
            estimated_cost_usd=0.0184,
            input_tokens=12400,
            output_tokens=3100,
        ),
    }
    for d, rep in reports.items():
        repo.mark_job_completed(jobs[d].id, rep)

    refreshed_jobs = {d: repo.get_job(jobs[d].id) for d in BENCHMARK_DEPTHS}
    m_paid = compute_mode_metrics(ResearchDepth.PAID, refreshed_jobs[ResearchDepth.PAID], reports[ResearchDepth.PAID])
    assert m_paid.table_count == 1
    assert m_paid.table_row_count == 3
    assert m_paid.numeric_fact_count >= 5
    assert m_paid.unique_domain_count == 3
    assert m_paid.estimated_cost_usd == pytest.approx(0.0184)
    assert m_paid.input_tokens == 12400
    assert m_paid.output_tokens == 3100

    assert format_cost_usd(None, depth=ResearchDepth.FREE) == "$0.00"
    assert format_cost_usd(None, depth=ResearchDepth.PAID) == "k. A."
    assert format_cost_usd(0.0) == "$0.00"
    assert format_cost_usd(0.00005) == "<$0.0001"
    assert format_cost_usd(0.0184) == "$0.0184"
    assert format_cost_usd(0.256) == "$0.26"
    assert format_token_pair(12400, 3100) == "12.4k / 3.1k"
    assert format_token_pair(0, 0) == "k. A."

    summary = build_comparison_summary(refreshed_jobs, reports)
    assert summary.all_completed is True
    assert summary.any_active is False
    assert summary.fastest_depth == ResearchDepth.FREE
    assert summary.most_sources_depth == ResearchDepth.PAID
    assert summary.most_detailed_depth == ResearchDepth.PAID
    assert summary.shared_domains == ["tegernsee.de"]
    assert summary.unique_domains_by_depth[ResearchDepth.FREE] == ["bayern.de"]
    assert summary.unique_domains_by_depth[ResearchDepth.PAID] == ["eibsee.de", "adac.de"]

    run = repo.create_benchmark_run(
        topic="Badeseen Bayern",
        focus_instructions="",
        report_format="compact",
        language="de",
        free_job_id=jobs[ResearchDepth.FREE].id,
        paid_job_id=jobs[ResearchDepth.PAID].id,
    )
    gw = _FakeVerdictGateway()
    verdict = evaluate_benchmark_with_ai_brain(run, reports, summary, gateway=gw)
    assert verdict.recommended_mode == "paid"
    assert len(verdict.mode_evaluations) == 2
    assert "MODUS: paid" in gw.prompts[0]
    assert "MODUS: free" in gw.prompts[0]
    assert "Kosten: $0.0184" in gw.prompts[0]
    repo.close()


def test_benchmark_launcher_creates_two_jobs_and_handles_partial_dispatch_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = SqlResearchRepository(SqliteExecutor(":memory:"))
    repo.initialize_schema()
    dispatched: list[tuple[str, ResearchDepth | None]] = []

    def _fake_dispatch(_self: object, job_id: str, depth: ResearchDepth | None = None) -> str:
        dispatched.append((job_id, depth))
        if depth == ResearchDepth.PAID:
            raise DispatchError("GitHub Token fehlt")
        return "OK"

    monkeypatch.setattr("src.research.benchmark_launcher.JobDispatcher.dispatch", _fake_dispatch)

    progress_steps: list[tuple[float, str]] = []
    run, warnings = launch_two_mode_benchmark(
        settings=AppSettings(),
        repository=repo,
        topic="Test Thema 2 Modi",
        focus_instructions="Fokus auf Preise",
        report_format="compact",
        language="de",
        on_progress=lambda pct, msg: progress_steps.append((pct, msg)),
    )

    assert len(progress_steps) >= 4
    assert progress_steps[0][0] > 0.0
    assert progress_steps[-1][0] == pytest.approx(1.0)
    assert all(b[0] >= a[0] for a, b in zip(progress_steps, progress_steps[1:], strict=False))

    assert len(dispatched) == 2
    assert [d for _, d in dispatched] == [ResearchDepth.FREE, ResearchDepth.PAID]
    assert len(warnings) == 1
    assert "paid" in warnings[0]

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
    assert repo.get_job(run.free_job_id) is None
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
        launch_btn = [btn for btn in at.button if "Free & Paid starten" in btn.label][0]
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
                    estimated_cost_usd=0.0 if depth == ResearchDepth.FREE else 0.0142,
                    input_tokens=3200 if depth == ResearchDepth.FREE else 14800,
                    output_tokens=900 if depth == ResearchDepth.FREE else 3400,
                ),
            )

        mp.setattr(
            "src.ui.views.benchmark_view.evaluate_benchmark_with_ai_brain",
            lambda _run, _reps, _sum: _FakeVerdictGateway().generate_structured("", "", BenchmarkVerdict),
        )

        at = AppTest.from_function(_entry).run()
        at.button(key="sidebar_nav_benchmark").click().run()
        assert not at.exception
        assert at.session_state["bm_run_selector"] == run.id

        # Zweiter Benchmark-Start wechselt den Dropdown sofort auf den neu gestarteten Lauf
        topic_input_2 = [inp for inp in at.text_input if "Test-Thema" in inp.label][0]
        topic_input_2.set_value("Zweiter Live Benchmark")
        launch_btn_2 = [btn for btn in at.button if "Free & Paid starten" in btn.label][0]
        launch_btn_2.click().run()
        assert not at.exception
        all_runs = repo.list_benchmark_runs()
        assert len(all_runs) == 2
        newest_run = [r for r in all_runs if r.id != run.id][0]
        assert at.session_state["bm_run_selector"] == newest_run.id
        assert at.query_params["benchmark_id"] == newest_run.id

        # Zurück auf den abgeschlossenen Lauf für die Vergleichs-Assertions
        at = AppTest.from_function(_entry)
        at.query_params["tab"] = "benchmark"
        at.query_params["benchmark_id"] = run.id
        at.run()
        assert not at.exception

        rendered_html = " ".join(m.value for m in at.main.markdown)
        assert "<script>alert(1)</script>" not in rendered_html
        assert "AI-Brain Modus-Vergleich" in rendered_html
        assert "($0)" not in rendered_html
        assert "Warteschlange" not in rendered_html
        assert "Kennzahlen im Direktvergleich" in rendered_html
        assert "$0.0142" in rendered_html
        assert "14.8k / 3.4k" in rendered_html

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
        assert not any("Free & Paid starten" in b.label for b in at.button)

    repo.close()


def test_page_lock_releases_overlay_even_on_exception() -> None:
    def _entry() -> None:
        from src.ui.launch_overlay import run_with_page_lock

        def _fail(on_progress: object) -> None:
            if callable(on_progress):
                on_progress(0.4, "Arbeite...")
            raise RuntimeError("boom")

        try:
            run_with_page_lock("Starte Test", "Initial...", _fail)
        except RuntimeError as exc:
            import streamlit as st

            st.error(f"Abgefangen: {exc}")

    at = AppTest.from_function(_entry).run()
    assert not at.exception
    assert any("Abgefangen: boom" in err.value for err in at.error)
    assert not any("rb-lock-backdrop" in m.value for m in at.markdown)


def test_resolve_duration_seconds_prefers_larger_wall_clock_duration() -> None:
    from src.domain.enums import JobStatus
    from src.domain.models import ResearchJob
    from src.research.mode_comparator import _resolve_duration_seconds

    job = ResearchJob(
        id="j_paid_slow",
        topic="Test",
        depth=ResearchDepth.PAID,
        status=JobStatus.COMPLETED,
        started_at="2026-12-17T17:17:14+00:00",
        completed_at="2026-12-17T17:39:56+00:00",
    )
    stale_report = _sample_report(
        "j_paid_slow",
        ResearchDepth.PAID,
        duration=143,
        markdown="## Inhalt\nText",
        urls=["https://example.org/1"],
    )
    assert _resolve_duration_seconds(job, stale_report) == 1362

    equal_ts_job = job.model_copy(update={"completed_at": job.started_at})
    assert _resolve_duration_seconds(equal_ts_job, stale_report) == 143
    assert _resolve_duration_seconds(None, stale_report) == 143
