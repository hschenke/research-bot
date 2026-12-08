"""Startet, stoppt und bereinigt parallele 3-Modi-Benchmarks (Fast, Standard, Deep)."""

from __future__ import annotations

from src.config.settings import AppSettings
from src.domain.benchmark_models import BENCHMARK_DEPTHS, BenchmarkRun
from src.domain.enums import JobStatus, ResearchDepth
from src.domain.exceptions import DispatchError
from src.domain.models import ResearchJob
from src.security.sanitization import validate_research_request
from src.storage.base_repository import ResearchRepository
from src.worker.dispatcher import JobDispatcher


def launch_three_mode_benchmark(
    *,
    settings: AppSettings,
    repository: ResearchRepository,
    topic: str,
    focus_instructions: str = "",
    report_format: str = "compact",
    language: str = "de",
    notify_email: str = "",
) -> tuple[BenchmarkRun, list[str]]:
    """Validiert Eingaben, legt 3 parallele Jobs (Fast/Standard/Deep) an und startet sie."""
    validated_requests = [
        validate_research_request(
            topic=topic,
            focus_instructions=focus_instructions,
            depth=depth,
            language=language,
            notify_email=notify_email,
            report_format=report_format,
        )
        for depth in BENCHMARK_DEPTHS
    ]

    jobs_by_depth: dict[ResearchDepth, ResearchJob] = {}
    for req in validated_requests:
        jobs_by_depth[req.depth] = repository.create_job(req)

    run = repository.create_benchmark_run(
        topic=validated_requests[0].topic,
        focus_instructions=validated_requests[0].focus_instructions,
        report_format=validated_requests[0].report_format,
        language=validated_requests[0].language,
        fast_job_id=jobs_by_depth[ResearchDepth.FAST].id,
        standard_job_id=jobs_by_depth[ResearchDepth.STANDARD].id,
        deep_job_id=jobs_by_depth[ResearchDepth.DEEP].id,
    )

    dispatcher = JobDispatcher(settings)
    warnings: list[str] = []
    for depth in BENCHMARK_DEPTHS:
        job = jobs_by_depth[depth]
        try:
            dispatcher.dispatch(job.id, depth=depth)
        except DispatchError as exc:
            warnings.append(f"{depth.value}: {exc}")

    return run, warnings


def stop_benchmark_run(
    run: BenchmarkRun,
    repository: ResearchRepository,
    settings: AppSettings,
) -> None:
    """Stoppt alle noch aktiven Jobs eines Benchmark-Laufs."""
    dispatcher = JobDispatcher(settings)
    for job_id in run.job_ids_by_depth().values():
        job = repository.get_job(job_id)
        if job is None or job.status not in {JobStatus.QUEUED, JobStatus.RUNNING}:
            continue
        repository.request_cancellation(job.id)
        dispatcher.stop_job_execution(job.id, worker_id=job.worker_id)


def delete_benchmark_run_and_jobs(
    run: BenchmarkRun,
    repository: ResearchRepository,
    settings: AppSettings,
) -> None:
    """Stoppt aktive Teiljobs, löscht alle 3 Jobs samt Berichten und entfernt den Benchmark-Lauf."""
    stop_benchmark_run(run, repository, settings)
    for job_id in run.job_ids_by_depth().values():
        repository.delete_job_and_report(job_id)
    repository.delete_benchmark_run(run.id)
