"""Storage-Tests: SQLite-Repository, atomares Job-Claiming, Checkpoints & Turso-Hrana-Protokoll."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock

from src.domain.enums import JobPhase, JobStatus, ResearchDepth
from src.domain.models import (
    ResearchPlan,
    ResearchReport,
    ResearchRequest,
    SourceCitation,
    SubTopicFinding,
    SubTopicPlan,
)
from src.storage.executor import SqliteExecutor
from src.storage.repository import SqlResearchRepository
from src.storage.turso_executor import TursoExecutor, normalize_turso_pipeline_url


def _make_memory_repo() -> SqlResearchRepository:
    repo = SqlResearchRepository(SqliteExecutor(":memory:"))
    repo.initialize_schema()
    return repo


class TestSqlResearchRepository:
    def test_job_lifecycle_atomic_claim_and_checkpoints(self) -> None:
        repo = _make_memory_repo()
        req = ResearchRequest(
            topic="Grüner Wasserstoff in Europa",
            focus_instructions="Kosten und Elektrolyse-Pipelines",
            depth=ResearchDepth.PAID,
            language="de",
            notify_email="analyst@beispiel.de",
        )
        job = repo.create_job(req)
        assert job.status == JobStatus.QUEUED
        assert job.depth == ResearchDepth.PAID

        assert repo.claim_job(job.id, worker_id="worker-1") is True
        assert repo.claim_job(job.id, worker_id="worker-2") is False

        plan = ResearchPlan(
            normalized_title="Wasserstoff-Infrastruktur 2026",
            objective_summary="Analyse der europäischen Kapazitäten.",
            subtopics=[
                SubTopicPlan(
                    index=1,
                    title="Elektrolyse-Kosten",
                    guiding_question="Wie entwickeln sich die CAPEX?",
                    search_queries=["electrolyzer capex europe 2026"],
                )
            ],
        )
        repo.save_plan_checkpoint(job.id, plan)
        repo.save_baseline_checkpoint(job.id, "Baseline Fakten...")
        repo.save_findings_checkpoint(
            job.id,
            [
                SubTopicFinding(
                    subtopic_index=1,
                    title="Elektrolyse-Kosten",
                    analysis_markdown="Die Kosten sanken deutlich.",
                    key_facts=["CAPEX sank um 18%"],
                    citations=[SourceCitation(url="https://example.com/h2", title="H2 Studie")],
                )
            ],
        )

        cp = repo.load_checkpoint(job.id)
        assert cp.plan is not None
        assert cp.plan.normalized_title == "Wasserstoff-Infrastruktur 2026"
        assert cp.baseline_markdown == "Baseline Fakten..."
        assert len(cp.findings) == 1
        assert cp.findings[0].key_facts == ["CAPEX sank um 18%"]

        report = ResearchReport(
            job_id=job.id,
            title="Dossier: Grüner Wasserstoff",
            topic=job.topic,
            depth=job.depth,
            language="de",
            executive_summary="Umfassende Zusammenfassung.",
            key_takeaways=["Punkt 1", "Punkt 2"],
            content_markdown="# Dossier\n\nInhalt mit Elektrolyse-Details.",
            citations=[SourceCitation(url="https://example.com/h2", title="H2 Studie")],
            duration_seconds=3720,
            created_at=datetime.now(UTC).isoformat(),
        )
        repo.mark_job_completed(job.id, report)
        repo.mark_job_email_sent(job.id)

        updated_job = repo.get_job(job.id)
        assert updated_job is not None
        assert updated_job.status == JobStatus.COMPLETED
        assert updated_job.email_sent is True

        found_reports = repo.list_reports(search_query="Elektrolyse")
        assert len(found_reports) == 1
        assert found_reports[0].title == "Dossier: Grüner Wasserstoff"
        repo.close()

    def test_stale_running_job_can_be_recovered_by_watchdog(self) -> None:
        executor = SqliteExecutor(":memory:")
        repo = SqlResearchRepository(executor)
        repo.initialize_schema()

        job = repo.create_job(ResearchRequest(topic="Verwaister Test-Job"))
        assert repo.claim_job(job.id, worker_id="crashed-worker") is True

        old_hb = (datetime.now(UTC) - timedelta(minutes=45)).isoformat()
        executor.execute("UPDATE research_jobs SET heartbeat_at = ? WHERE id = ?", (old_hb, job.id))

        claimable = repo.find_claimable_job_ids(stale_timeout_minutes=20)
        assert job.id in claimable
        assert repo.claim_job(job.id, worker_id="recovery-worker", stale_timeout_minutes=20) is True
        repo.close()

    def test_cancellation_requeue_and_bulk_cleanup(self) -> None:
        executor = SqliteExecutor(":memory:")
        repo = SqlResearchRepository(executor)
        repo.initialize_schema()

        job = repo.create_job(ResearchRequest(topic="Abzubrechender Auftrag"))
        repo.claim_job(job.id, worker_id="w1")
        repo.update_progress(job.id, JobPhase.INVESTIGATING, 45, "Schritt 2/4")

        assert repo.request_cancellation(job.id) is True
        cancelled_now = repo.get_job(job.id)
        assert cancelled_now is not None
        assert cancelled_now.status == JobStatus.CANCELLED
        assert repo.is_cancellation_requested(job.id) is True

        repo.update_progress(job.id, JobPhase.SYNTHESIZING, 90, "Später Schritt")
        repo.mark_job_failed(job.id, "Später Fehler")
        assert repo.get_job(job.id).status == JobStatus.CANCELLED  # type: ignore[union-attr]

        assert repo.requeue_job_from_checkpoint(job.id) is True
        requeued = repo.get_job(job.id)
        assert requeued is not None
        assert requeued.status == JobStatus.QUEUED
        assert requeued.cancel_requested is False

        j_stuck = repo.create_job(ResearchRequest(topic="Hängender Abbruch"))
        j_failed = repo.create_job(ResearchRequest(topic="Fehlgeschlagener Job"))
        repo.claim_job(j_stuck.id, worker_id="w-stuck")
        executor.execute("UPDATE research_jobs SET cancel_requested = 1 WHERE id = ?", (j_stuck.id,))
        repo.mark_job_failed(j_failed.id, "503 high demand")

        assert repo.cleanup_stuck_cancellations() == 1
        assert repo.count_jobs(statuses=(JobStatus.RUNNING, JobStatus.QUEUED)) == 1
        assert repo.delete_jobs_by_status((JobStatus.CANCELLED, JobStatus.FAILED)) == 2
        repo.close()

    def test_legacy_depths_benchmark_schema_and_overrides_migrate_gracefully(self) -> None:
        executor = SqliteExecutor(":memory:")
        repo = SqlResearchRepository(executor)
        repo.initialize_schema()

        job = repo.create_job(ResearchRequest(topic="Legacy Marathon-Auftrag", depth=ResearchDepth.PAID))
        for legacy_paid in ("standard", "deep", "exhaustive"):
            executor.execute("UPDATE research_jobs SET depth = ? WHERE id = ?", (legacy_paid, job.id))
            loaded_job = repo.get_job(job.id)
            assert loaded_job is not None
            assert loaded_job.depth == ResearchDepth.PAID

        free_job = repo.create_job(ResearchRequest(topic="Legacy Quick-Auftrag", depth=ResearchDepth.FREE))
        for legacy_free in ("fast", "quick"):
            executor.execute("UPDATE research_jobs SET depth = ? WHERE id = ?", (legacy_free, free_job.id))
            loaded_free = repo.get_job(free_job.id)
            assert loaded_free is not None
            assert loaded_free.depth == ResearchDepth.FREE

        report = ResearchReport(
            job_id=job.id,
            title="Legacy Paid Report",
            topic=job.topic,
            depth=ResearchDepth.PAID,
            language="de",
            executive_summary="Kurzfassung.",
            key_takeaways=["Punkt 1"],
            content_markdown="# Legacy Paid Report\n\nText.",
            citations=[],
            duration_seconds=600,
            created_at=datetime.now(UTC).isoformat(),
        )
        repo.mark_job_completed(job.id, report)
        executor.execute("UPDATE research_reports SET depth = 'fast' WHERE job_id = ?", (job.id,))
        reports = repo.list_reports(limit=5)
        assert len(reports) == 1
        assert reports[0].depth == ResearchDepth.FREE

        legacy_overrides = {
            "default_depth": "standard",
            "default_model": "gemini-3.5-flash-lite",
            "available_models": ["gemini-3.5-flash-lite"],
            "model_routing": {"max_rpm": 12, "enable_reddit_search": True},
            "depth_profiles": {
                "fast": {"label": "Custom Free", "enable_deep_verification": False},
                "standard": {"label": "Custom Paid", "single_pass": False},
                "deep": {"label": "Removed Deep", "followup_rounds": 2},
                "exhaustive": {"label": "Extrem", "estimated_duration_label": "> 60 Min."},
            },
            "prompts": {"deep_verification_system_prompt": "alt"},
            "style": {"sources_heading_de": "## Historische Quellen"},
        }
        executor.execute(
            "INSERT INTO app_domain_config (config_key, config_json, updated_at) VALUES (?, ?, ?)",
            ("active_domain_overrides", json.dumps(legacy_overrides), datetime.now(UTC).isoformat()),
        )
        migrated_cfg = repo.get_domain_config()
        assert migrated_cfg.default_depth == ResearchDepth.PAID
        assert migrated_cfg.get_depth_profile(ResearchDepth.FREE).label == "Custom Free"
        assert migrated_cfg.get_depth_profile(ResearchDepth.PAID).label == "Custom Paid"
        assert migrated_cfg.style.sources_heading_de == "## Historische Quellen"
        repo.close()

    def test_legacy_three_mode_benchmark_table_migrates_without_breaking(self) -> None:
        executor = SqliteExecutor(":memory:")
        executor.execute(
            """
            CREATE TABLE benchmark_runs (
                id TEXT PRIMARY KEY,
                topic TEXT NOT NULL,
                focus_instructions TEXT NOT NULL DEFAULT '',
                report_format TEXT NOT NULL DEFAULT 'compact',
                language TEXT NOT NULL DEFAULT 'de',
                fast_job_id TEXT NOT NULL,
                standard_job_id TEXT NOT NULL,
                deep_job_id TEXT NOT NULL,
                ai_verdict_json TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )
            """,
            (),
        )
        executor.execute(
            """
            INSERT INTO benchmark_runs (
                id, topic, fast_job_id, standard_job_id, deep_job_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            ("bm_legacy1", "Alter 3-Modi-Lauf", "j_old_fast", "j_old_std", "j_old_deep", datetime.now(UTC).isoformat()),
        )

        repo = SqlResearchRepository(executor)
        repo.initialize_schema()

        legacy_run = repo.get_benchmark_run("bm_legacy1")
        assert legacy_run is not None
        assert legacy_run.free_job_id == "j_old_fast"
        assert legacy_run.paid_job_id == "j_old_std"

        new_run = repo.create_benchmark_run(
            topic="Neuer 2-Modi-Lauf",
            focus_instructions="",
            report_format="compact",
            language="de",
            free_job_id="j_new_free",
            paid_job_id="j_new_paid",
        )
        assert new_run.free_job_id == "j_new_free"
        assert new_run.paid_job_id == "j_new_paid"
        repo.close()

    def test_initialize_schema_stays_compatible_with_legacy_allow_paid_column(self) -> None:
        executor = SqliteExecutor(":memory:")
        executor.execute(
            """
            CREATE TABLE research_jobs (
                id TEXT PRIMARY KEY,
                topic TEXT NOT NULL,
                focus_instructions TEXT NOT NULL DEFAULT '',
                depth TEXT NOT NULL DEFAULT 'standard',
                report_format TEXT NOT NULL DEFAULT 'compact',
                language TEXT NOT NULL DEFAULT 'de',
                notify_email TEXT NOT NULL DEFAULT '',
                allow_paid INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'queued',
                phase TEXT NOT NULL DEFAULT 'queued',
                progress_percent INTEGER NOT NULL DEFAULT 0,
                status_message TEXT NOT NULL DEFAULT '',
                error_message TEXT NOT NULL DEFAULT '',
                cancel_requested INTEGER NOT NULL DEFAULT 0,
                email_sent INTEGER NOT NULL DEFAULT 0,
                worker_id TEXT NOT NULL DEFAULT '',
                plan_json TEXT NOT NULL DEFAULT '',
                baseline_markdown TEXT NOT NULL DEFAULT '',
                findings_json TEXT NOT NULL DEFAULT '[]',
                progress_log_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                started_at TEXT,
                completed_at TEXT,
                heartbeat_at TEXT
            )
            """,
            (),
        )
        executor.execute(
            "INSERT INTO research_jobs (id, topic, allow_paid, created_at) VALUES (?, ?, ?, ?)",
            ("legacy123456", "Alter Bestandslauf", 1, datetime.now(UTC).isoformat()),
        )

        repo = SqlResearchRepository(executor)
        repo.initialize_schema()

        legacy_job = repo.get_job("legacy123456")
        assert legacy_job is not None
        assert legacy_job.topic == "Alter Bestandslauf"

        new_job = repo.create_job(ResearchRequest(topic="Neuer Hybrid-Lauf"))
        assert new_job.topic == "Neuer Hybrid-Lauf"
        repo.close()


class TestTursoExecutorProtocol:
    def test_normalizes_libsql_and_https_urls(self) -> None:
        assert (
            normalize_turso_pipeline_url("libsql://my-db-hschenke.turso.io")
            == "https://my-db-hschenke.turso.io/v2/pipeline"
        )
        assert (
            normalize_turso_pipeline_url("https://my-db.turso.io/")
            == "https://my-db.turso.io/v2/pipeline"
        )

    def test_executes_and_decodes_hrana_v2_pipeline(self) -> None:
        turso = TursoExecutor("libsql://demo.turso.io", auth_token="tok_test")
        fake_response = MagicMock()
        fake_response.status_code = 200
        fake_response.json.return_value = {
            "results": [
                {
                    "type": "ok",
                    "response": {
                        "type": "execute",
                        "result": {
                            "cols": [{"name": "id"}, {"name": "progress_percent"}],
                            "rows": [
                                [
                                    {"type": "text", "value": "abc123"},
                                    {"type": "integer", "value": "75"},
                                ]
                            ],
                            "affected_row_count": 1,
                        },
                    },
                },
                {"type": "ok", "response": {"type": "close"}},
            ]
        }
        turso._session.post = MagicMock(return_value=fake_response)  # type: ignore[method-assign]

        result = turso.execute("SELECT id, progress_percent FROM research_jobs WHERE id = ?", ("abc123",))
        assert result.affected_rows == 1
        assert result.rows == [{"id": "abc123", "progress_percent": 75}]

        sent_payload: dict[str, Any] = turso._session.post.call_args.kwargs["json"]
        assert sent_payload["requests"][0]["stmt"]["args"] == [{"type": "text", "value": "abc123"}]
        turso.close()
