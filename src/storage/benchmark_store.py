"""Parametrisierter Persistenz-Store für 2-Modi-Benchmark-Läufe (`Free` vs. `Paid`, SQLite & Turso)."""

from __future__ import annotations

import uuid
from typing import Any

from src.domain.benchmark_models import BenchmarkRun, BenchmarkVerdict
from src.storage.base_repository import utc_now_iso
from src.storage.executor import SqlExecutor


def _map_row_to_benchmark(row: dict[str, Any]) -> BenchmarkRun:
    """Konvertiert eine Datenbankzeile aus `benchmark_runs` abwärtskompatibel in `BenchmarkRun`."""
    free_job_id = str(row.get("free_job_id") or row.get("fast_job_id") or "")
    paid_job_id = str(row.get("paid_job_id") or row.get("standard_job_id") or "")
    return BenchmarkRun(
        id=str(row["id"]),
        topic=str(row["topic"]),
        focus_instructions=str(row.get("focus_instructions") or ""),
        report_format=str(row.get("report_format") or "compact"),
        language=str(row.get("language") or "de"),
        free_job_id=free_job_id,
        paid_job_id=paid_job_id,
        ai_verdict_json=str(row.get("ai_verdict_json") or ""),
        created_at=str(row.get("created_at") or ""),
    )


class BenchmarkStore:
    """Kapselt alle parametrisierten SQL-Zugriffe für `benchmark_runs`."""

    def __init__(self, executor: SqlExecutor) -> None:
        self._executor = executor

    def create_run(
        self,
        *,
        topic: str,
        focus_instructions: str,
        report_format: str,
        language: str,
        free_job_id: str,
        paid_job_id: str,
    ) -> BenchmarkRun:
        """Speichert einen neuen 2-Modi-Benchmark-Lauf atomar und abwärtskompatibel in der Datenbank."""
        run_id = uuid.uuid4().hex[:12]
        now_iso = utc_now_iso()
        clean_free = free_job_id.strip()
        clean_paid = paid_job_id.strip()
        self._executor.execute(
            """
            INSERT INTO benchmark_runs (
                id, topic, focus_instructions, report_format, language,
                free_job_id, paid_job_id, fast_job_id, standard_job_id, deep_job_id,
                ai_verdict_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                topic,
                focus_instructions,
                report_format,
                language,
                clean_free,
                clean_paid,
                clean_free,
                clean_paid,
                "",
                "",
                now_iso,
            ),
        )
        created = self.get_run(run_id)
        if created is None:
            raise RuntimeError(f"Benchmark-Lauf '{run_id}' konnte nicht gelesen werden.")
        return created

    def get_run(self, run_id: str) -> BenchmarkRun | None:
        """Lädt einen einzelnen Benchmark-Lauf anhand seiner ID."""
        res = self._executor.execute(
            "SELECT * FROM benchmark_runs WHERE id = ? LIMIT 1",
            (run_id.strip(),),
        )
        return _map_row_to_benchmark(res.rows[0]) if res.rows else None

    def list_runs(self, limit: int = 30) -> list[BenchmarkRun]:
        """Listet Benchmark-Läufe absteigend nach Erstellungszeitpunkt auf."""
        safe_limit = max(1, min(int(limit), 100))
        res = self._executor.execute(
            "SELECT * FROM benchmark_runs ORDER BY created_at DESC LIMIT ?",
            (safe_limit,),
        )
        return [_map_row_to_benchmark(row) for row in res.rows]

    def save_verdict(self, run_id: str, verdict: BenchmarkVerdict) -> None:
        """Persistiert ein erstelltes AI-Brain-Vergleichsurteil am Benchmark-Lauf."""
        self._executor.execute(
            "UPDATE benchmark_runs SET ai_verdict_json = ? WHERE id = ?",
            (verdict.model_dump_json(), run_id.strip()),
        )

    def delete_run(self, run_id: str) -> bool:
        """Löscht einen Benchmark-Lauf anhand seiner ID."""
        res = self._executor.execute(
            "DELETE FROM benchmark_runs WHERE id = ?",
            (run_id.strip(),),
        )
        return res.affected_rows > 0
