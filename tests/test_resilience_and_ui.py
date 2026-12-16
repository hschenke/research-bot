"""Tests für Teilergebnisse, Live-Aktionsanzeige, Tab-Stabilität und sauberes UI."""

from __future__ import annotations

from pathlib import Path
from typing import TypeVar

import pytest
from pydantic import BaseModel
from src.config.settings import AppSettings
from src.domain.enums import JobPhase, JobStatus, ResearchDepth
from src.domain.exceptions import LLMProviderError
from src.domain.models import ResearchReport, ResearchRequest, SourceCitation
from src.research.brain_gateway import GroundedGeneration
from src.research.orchestrator import ResearchOrchestrator
from src.storage.executor import SqliteExecutor
from src.storage.repository import SqlResearchRepository
from streamlit.testing.v1 import AppTest

ModelT = TypeVar("ModelT", bound=BaseModel)


class _QuotaOnThirdSubtopicLLM:
    """Simuliert 2 erfolgreiche Teilgebiete und einen 429-Quota-Abbruch beim 3. Teilgebiet."""

    def __init__(self) -> None:
        self.grounded_calls = 0

    def generate_structured(
        self,
        prompt: str,
        system_instruction: str,
        schema_cls: type[ModelT],
    ) -> ModelT:
        _ = (prompt, system_instruction)
        if "subtopics" in schema_cls.model_fields:
            return schema_cls.model_validate(
                {
                    "normalized_title": "Beste Badegebiete Europas",
                    "objective_summary": "Wasserqualität, Infrastruktur und Klima.",
                    "subtopics": [
                        {"title": "Wasserqualität", "guiding_question": "Q1", "search_queries": ["s1"]},
                        {"title": "Infrastruktur", "guiding_question": "Q2", "search_queries": ["s2"]},
                        {"title": "Risikoanalyse", "guiding_question": "Q3", "search_queries": ["s3"]},
                    ],
                }
            )
        raise LLMProviderError("Error code: 429 - You exceeded your current quota (too_many_requests)")

    def generate_grounded(
        self,
        prompt: str,
        system_instruction: str,
    ) -> GroundedGeneration:
        _ = prompt
        self.grounded_calls += 1
        if "Teilgebiet 3" in system_instruction:
            raise LLMProviderError("Error code: 429 - too_many_requests")
        return GroundedGeneration(
            text="Verifizierte Fakten zum Badegebiet.\n- Exzellente Wasserqualität nach EU-Norm.",
            citations=[SourceCitation(url="https://example.org/badesee", title="EU Badegewässerbericht")],
        )


def test_live_action_updates_status_without_polluting_progress_log() -> None:
    repo = SqlResearchRepository(SqliteExecutor(":memory:"))
    repo.initialize_schema()
    job = repo.create_job(ResearchRequest(topic="Live-Action Test"))
    repo.claim_job(job.id, worker_id="w1")

    repo.update_progress(
        job.id,
        phase=JobPhase.INVESTIGATING,
        progress_percent=50,
        message="Teilgebiet abgeschlossen (1/3): Wasserqualität",
        live_status_override="[Teilgebiet 2/3] 🧠 AI-Brain Web-Recherche (auto)...",
    )
    mid_job = repo.get_job(job.id)
    assert mid_job is not None
    assert mid_job.status_message == "[Teilgebiet 2/3] 🧠 AI-Brain Web-Recherche (auto)..."
    assert mid_job.progress_log[-1].message == "Teilgebiet abgeschlossen (1/3): Wasserqualität"
    log_count_before = len(mid_job.progress_log)

    repo.update_live_action(job.id, "[Teilgebiet 2/3] 🔎 Werte Quellen aus...")
    after_job = repo.get_job(job.id)
    assert after_job is not None
    assert after_job.status_message == "[Teilgebiet 2/3] 🔎 Werte Quellen aus..."
    assert len(after_job.progress_log) == log_count_before
    repo.close()


def test_orchestrator_completes_with_partial_result_on_429_instead_of_failing() -> None:
    repo = SqlResearchRepository(SqliteExecutor(":memory:"))
    repo.initialize_schema()

    job = repo.create_job(ResearchRequest(topic="bestes gebiet zum baden", depth=ResearchDepth.FREE))
    report = ResearchOrchestrator(AppSettings(), repo, _QuotaOnThirdSubtopicLLM()).execute_job(
        job.id, worker_id="free-worker"
    )

    assert report is not None
    assert "Hinweis (Teilergebnis)" in report.content_markdown
    assert "## 1. Wasserqualität" in report.content_markdown
    assert "## 2. Infrastruktur" in report.content_markdown

    final_job = repo.get_job(job.id)
    assert final_job is not None
    assert final_job.status == JobStatus.COMPLETED
    assert "(2/3 Teilgebiete)" in final_job.status_message
    repo.close()


def test_stop_and_resume_buttons_stay_on_active_jobs_tab(tmp_path: Path) -> None:
    db_file = tmp_path / "ui_nav_test.db"
    settings = AppSettings(sqlite_path=str(db_file), app_password="")
    repo = SqlResearchRepository(SqliteExecutor(str(db_file)))
    repo.initialize_schema()
    job = repo.create_job(ResearchRequest(topic="Tab-Bleibe-Test", depth=ResearchDepth.FREE))
    repo.claim_job(job.id, worker_id="local-w1")

    def _entry() -> None:
        from src.ui.app import run_streamlit_app as _run

        _run()

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("src.ui.app.load_app_settings", lambda: settings)
        mp.setattr("src.ui.views.new_research_view.is_ai_brain_configured", lambda: True)
        mp.setattr("src.ui.views.active_jobs_view.JobDispatcher.dispatch", lambda *_a, **_kw: "Turbo")
        mp.setattr("src.ui.views.active_jobs_view.JobDispatcher.stop_job_execution", lambda *_a, **_kw: None)
        mp.setattr("src.ui.views.active_jobs_view.JobDispatcher.auto_recover_stale_jobs", lambda *_a, **_kw: 0)

        at = AppTest.from_function(_entry).run()
        at.button(key="sidebar_nav_jobs").click().run()
        assert at.session_state["main_navigation_tab"] == "⏳ Jobs"

        at.button(key=f"cancel_{job.id}").click().run()
        cancelled_job = repo.get_job(job.id)
        assert cancelled_job is not None
        assert cancelled_job.status == JobStatus.CANCELLED
        assert at.session_state["main_navigation_tab"] == "⏳ Jobs"

        at.button(key=f"retry_{job.id}").click().run()
        resumed_job = repo.get_job(job.id)
        assert resumed_job is not None
        assert resumed_job.status == JobStatus.QUEUED
        assert at.session_state["main_navigation_tab"] == "⏳ Jobs"

    repo.close()


def test_job_submission_switches_to_jobs_and_report_button_switches_to_reports(tmp_path: Path) -> None:
    db_file = tmp_path / "ui_flow_test.db"
    settings = AppSettings(sqlite_path=str(db_file), app_password="", email_to="notify@example.com")
    repo = SqlResearchRepository(SqliteExecutor(str(db_file)))
    repo.initialize_schema()

    done_job = repo.create_job(ResearchRequest(topic="Fertiger Test-Bericht", depth=ResearchDepth.FREE))
    repo.claim_job(done_job.id, worker_id="w1")
    repo.mark_job_completed(
        done_job.id,
        report=ResearchReport(
            job_id=done_job.id,
            topic="Fertiger Test-Bericht",
            title="Fertiger Test-Bericht",
            executive_summary="Alles super.",
            content_markdown="## Zusammenfassung\nAlles super.",
            citations=[],
            duration_seconds=12,
            depth=ResearchDepth.FREE,
            language="de",
        ),
    )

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
        topic_input = [inp for inp in at.text_input if "Recherche-Thema" in inp.label][0]
        topic_input.set_value("Test Thema für Job-Navigation")
        submit_btn = [btn for btn in at.button if "Recherche starten" in btn.label][0]
        submit_btn.click().run()
        assert not at.exception

        assert at.session_state["main_navigation_tab"] == "⏳ Jobs"
        assert at.query_params.get("tab") == "jobs"
        assert any("erfolgreich gestartet" in s.value for s in at.success)
        assert repo.list_jobs(limit=1)[0].notify_email == "notify@example.com"

        at.button(key=f"view_rep_{done_job.id}").click().run()
        assert not at.exception
        assert at.session_state["main_navigation_tab"] == "📚 Reports"
        assert at.query_params.get("job_id") == str(done_job.id)

    repo.close()


def test_cleaned_ui_hides_sidebar_nav_before_login_and_removes_redundancies(tmp_path: Path) -> None:
    db_file = tmp_path / "ui_clean_auth_test.db"
    settings = AppSettings(sqlite_path=str(db_file), app_password="super-secret-password")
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
        nav_keys = ("new", "jobs", "reports", "rules")
        sidebar_btn_keys = [getattr(b, "key", None) for b in at.sidebar.button]
        for nav_key in nav_keys:
            assert f"sidebar_nav_{nav_key}" not in sidebar_btn_keys

        pw_input = [inp for inp in at.text_input if inp.label == "Passwort"][0]
        pw_input.set_value("super-secret-password")
        login_btn = [btn for btn in at.button if btn.label == "Login"][0]
        login_btn.click().run()
        assert not at.exception

        sidebar_btn_keys_after = [getattr(b, "key", None) for b in at.sidebar.button]
        for nav_key in nav_keys:
            assert f"sidebar_nav_{nav_key}" in sidebar_btn_keys_after
        assert "sidebar_logout_btn" in sidebar_btn_keys_after

        from src.__version__ import __version__

        non_style_markdown = " ".join(m.value for m in at.main.markdown if "<style>" not in m.value)
        assert f"v{__version__}" not in non_style_markdown
        assert any(f"v{__version__}" in m.value for m in at.sidebar.markdown)

    repo.close()


def test_stale_session_domain_config_invalidates_cleanly_after_deploy(tmp_path: Path) -> None:
    db_file = tmp_path / "ui_stale_cfg_test.db"
    settings = AppSettings(sqlite_path=str(db_file), app_password="")
    repo = SqlResearchRepository(SqliteExecutor(str(db_file)))
    repo.initialize_schema()

    def _entry() -> None:
        import streamlit as st
        from src.config.domain_loader import load_default_domain_config
        from src.ui.app import DOMAIN_CONFIG_CACHE_KEY, DOMAIN_CONFIG_VERSION_KEY, run_streamlit_app

        if "_injected_stale_once" not in st.session_state:
            st.session_state["_injected_stale_once"] = True
            # Simuliert einen veralteten Session-Cache vor einem Deploy (alte Version / alter Default)
            stale_cfg = load_default_domain_config().model_copy(update={"default_depth": "standard"})  # type: ignore[arg-type]
            st.session_state[DOMAIN_CONFIG_CACHE_KEY] = stale_cfg
            st.session_state[DOMAIN_CONFIG_VERSION_KEY] = "0.20.1"
        run_streamlit_app()

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("src.ui.app.load_app_settings", lambda: settings)
        mp.setattr("src.ui.views.new_research_view.is_ai_brain_configured", lambda: True)
        mp.setattr("src.ui.views.active_jobs_view.JobDispatcher.auto_recover_stale_jobs", lambda *_a, **_kw: 0)

        at = AppTest.from_function(_entry).run()
        assert not at.exception
        mode_sb = [sb for sb in at.selectbox if sb.label == "⚡ Modus"][0]
        assert list(mode_sb.options) == ["🆓 Free", "💎 Paid"]

        at.button(key="sidebar_nav_rules").click().run()
        assert not at.exception

    repo.close()


def test_admin_login_never_exposes_token_in_url_and_url_admin_token_is_rejected(tmp_path: Path) -> None:
    from src.security.auth import generate_admin_token

    db_file = tmp_path / "ui_auth_url_sec.db"
    settings = AppSettings(sqlite_path=str(db_file), app_password="super-secret-password")
    repo = SqlResearchRepository(SqliteExecutor(str(db_file)))
    repo.initialize_schema()

    def _entry() -> None:
        from src.ui.app import run_streamlit_app as _run

        _run()

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("src.ui.app.load_app_settings", lambda: settings)
        mp.setattr("src.ui.views.new_research_view.is_ai_brain_configured", lambda: True)
        mp.setattr("src.ui.views.active_jobs_view.JobDispatcher.auto_recover_stale_jobs", lambda *_a, **_kw: 0)

        # 1. Kopierter Admin-Token in der URL darf KEINEN Admin-Zugriff gewähren und wird entfernt
        at_hijack = AppTest.from_function(_entry)
        at_hijack.query_params["auth"] = generate_admin_token("super-secret-password")
        at_hijack.run()
        assert not at_hijack.exception
        assert "auth" not in at_hijack.query_params
        assert "sidebar_logout_btn" not in [getattr(b, "key", None) for b in at_hijack.sidebar.button]

        # 2. Regulärer Passwort-Login darf niemals `?auth=adm:...` in die URL schreiben
        pw_input = [inp for inp in at_hijack.text_input if inp.label == "Passwort"][0]
        pw_input.set_value("super-secret-password")
        login_btn = [btn for btn in at_hijack.button if btn.label == "Login"][0]
        login_btn.click().run()
        assert not at_hijack.exception
        assert "auth" not in at_hijack.query_params
        assert "sidebar_logout_btn" in [getattr(b, "key", None) for b in at_hijack.sidebar.button]

    repo.close()


def test_admin_cookie_persists_across_reload_even_when_percent_encoded(tmp_path: Path) -> None:
    from urllib.parse import quote

    from src.config.constants import AUTH_COOKIE_NAME
    from src.security.auth import generate_admin_token

    db_file = tmp_path / "ui_auth_cookie_reload.db"
    settings = AppSettings(sqlite_path=str(db_file), app_password="super-secret-password")
    repo = SqlResearchRepository(SqliteExecutor(str(db_file)))
    repo.initialize_schema()

    token = generate_admin_token("super-secret-password")
    encoded_cookie_value = quote(token, safe="")
    assert "%3A" in encoded_cookie_value

    def _entry() -> None:
        from src.ui.app import run_streamlit_app as _run

        _run()

    class _FakeContext:
        def __init__(self, cookies: dict[str, str]) -> None:
            self.cookies = cookies

    for cookie_val in (token, encoded_cookie_value):
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("src.ui.app.load_app_settings", lambda: settings)
            mp.setattr("src.ui.views.new_research_view.is_ai_brain_configured", lambda: True)
            mp.setattr("src.ui.views.active_jobs_view.JobDispatcher.auto_recover_stale_jobs", lambda *_a, **_kw: 0)
            mp.setattr("src.ui.auth_view.st.context", _FakeContext({AUTH_COOKIE_NAME: cookie_val}))

            # Frische Session (wie nach F5-Reload) muss allein über das Cookie als ADMIN eingeloggt bleiben
            at = AppTest.from_function(_entry).run()
            assert not at.exception
            assert "auth" not in at.query_params
            assert "sidebar_logout_btn" in [getattr(b, "key", None) for b in at.sidebar.button]

    # Simuliert Streamlit Community Cloud: st.context.cookies leer, aber Cookie-Bridge liefert Token
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("src.ui.app.load_app_settings", lambda: settings)
        mp.setattr("src.ui.views.new_research_view.is_ai_brain_configured", lambda: True)
        mp.setattr("src.ui.views.active_jobs_view.JobDispatcher.auto_recover_stale_jobs", lambda *_a, **_kw: 0)
        mp.setattr("src.ui.auth_view.st.context", _FakeContext({}))
        mp.setattr("src.ui.auth_view._mount_cookie_bridge", lambda action, **_kw: token if action == "read" else "")

        at_cloud = AppTest.from_function(_entry).run()
        assert not at_cloud.exception
        assert "auth" not in at_cloud.query_params
        assert "sidebar_logout_btn" in [getattr(b, "key", None) for b in at_cloud.sidebar.button]

    # Solange die Cookie-Bridge noch antwortet (`None`), darf die Login-Maske nicht kurz aufblitzen
    with pytest.MonkeyPatch.context() as mp:
        mp.delenv("PYTEST_CURRENT_TEST", raising=False)
        mp.setattr("src.ui.app.load_app_settings", lambda: settings)
        mp.setattr("src.ui.views.new_research_view.is_ai_brain_configured", lambda: True)
        mp.setattr("src.ui.views.active_jobs_view.JobDispatcher.auto_recover_stale_jobs", lambda *_a, **_kw: 0)
        mp.setattr("src.ui.auth_view.st.context", _FakeContext({}))
        mp.setattr("src.ui.auth_view._mount_cookie_bridge", lambda action, **_kw: None if action == "read" else "")

        at_probe = AppTest.from_function(_entry).run()
        assert not at_probe.exception
        assert not any(inp.label == "Passwort" for inp in at_probe.text_input)
        assert any("Prüfe Sitzung" in c.value for c in at_probe.caption)

    repo.close()


def test_reports_view_switches_report_on_first_selection(tmp_path: Path) -> None:
    db_file = tmp_path / "ui_reports_switch.db"
    settings = AppSettings(sqlite_path=str(db_file), app_password="")
    repo = SqlResearchRepository(SqliteExecutor(str(db_file)))
    repo.initialize_schema()

    job1 = repo.create_job(ResearchRequest(topic="Erstes Thema", depth=ResearchDepth.PAID))
    job2 = repo.create_job(ResearchRequest(topic="Zweites Thema", depth=ResearchDepth.FREE))
    for job, title, body in (
        (job1, "Erster Bericht Titel", "Eindeutiger Inhalt Nummer Eins."),
        (job2, "Zweiter Bericht Titel", "Eindeutiger Inhalt Nummer Zwei."),
    ):
        assert repo.claim_job(job.id, worker_id="worker-1") is True
        repo.mark_job_completed(
            job.id,
            ResearchReport(
                job_id=job.id,
                topic=job.topic,
                title=title,
                executive_summary="Kurz",
                content_markdown=f"# {title}\n\n{body}",
                citations=[SourceCitation(url="https://example.org", title="Example")],
                depth=job.depth,
                language=job.language,
                duration_seconds=12,
                created_at=job.created_at,
            ),
        )

    def _entry() -> None:
        from src.ui.app import run_streamlit_app as _run

        _run()

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("src.ui.app.load_app_settings", lambda: settings)
        mp.setattr("src.ui.views.new_research_view.is_ai_brain_configured", lambda: True)
        mp.setattr("src.ui.views.active_jobs_view.JobDispatcher.auto_recover_stale_jobs", lambda *_a, **_kw: 0)

        at = AppTest.from_function(_entry).run()
        at.button(key="sidebar_nav_reports").click().run()
        assert not at.exception

        first_selected = at.selectbox(key="reports_selected_job_id").value
        other_id = job2.id if first_selected == job1.id else job1.id
        other_body = "Eindeutiger Inhalt Nummer Zwei." if other_id == job2.id else "Eindeutiger Inhalt Nummer Eins."

        at.selectbox(key="reports_selected_job_id").select(other_id).run()
        assert not at.exception
        assert at.selectbox(key="reports_selected_job_id").value == other_id
        assert at.query_params["job_id"] == other_id
        assert any(other_body in m.value for m in at.markdown)

    repo.close()
