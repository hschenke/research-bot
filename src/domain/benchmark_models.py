"""Unveränderliche Domain-Modelle für 2-Modi-Benchmarks (`Free` vs. `Paid`) und Vergleiche."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from src.domain.enums import JobStatus, ResearchDepth

BENCHMARK_DEPTHS: tuple[ResearchDepth, ...] = (
    ResearchDepth.FREE,
    ResearchDepth.PAID,
)


class BenchmarkRun(BaseModel):
    """Gruppiert zwei parallel gestartete Recherche-Jobs (Free, Paid) zu einem Thema."""

    model_config = ConfigDict(frozen=True)

    id: str
    topic: str
    focus_instructions: str = ""
    report_format: str = "compact"
    language: str = "de"
    free_job_id: str
    paid_job_id: str
    ai_verdict_json: str = ""
    created_at: str = ""

    def job_id_for_depth(self, depth: ResearchDepth) -> str:
        """Gibt die Job-ID für den angeforderten Modus zurück."""
        mapping = self.job_ids_by_depth()
        return mapping[depth]

    def job_ids_by_depth(self) -> dict[ResearchDepth, str]:
        """Liefert die Zuordnung beider Modi auf ihre jeweilige Job-ID."""
        return {
            ResearchDepth.FREE: self.free_job_id,
            ResearchDepth.PAID: self.paid_job_id,
        }


class ModeReportMetrics(BaseModel):
    """Quantitative Kennzahlen eines einzelnen Modus innerhalb eines Benchmark-Laufs."""

    model_config = ConfigDict(frozen=True)

    depth: ResearchDepth
    job_id: str
    status: JobStatus
    progress_percent: int = 0
    status_message: str = ""
    duration_seconds: int = 0
    estimated_cost_usd: float | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    thought_tokens: int = 0
    word_count: int = 0
    section_count: int = 0
    table_count: int = 0
    table_row_count: int = 0
    source_count: int = 0
    unique_domain_count: int = 0
    inline_link_count: int = 0
    numeric_fact_count: int = 0
    takeaway_count: int = 0
    unique_domains: list[str] = Field(default_factory=list)


class ModeComparisonSummary(BaseModel):
    """Aggregierter Vergleich beider Modi (`Free` vs. `Paid`) inklusive Quellen-Überschneidung."""

    model_config = ConfigDict(frozen=True)

    metrics_by_depth: dict[ResearchDepth, ModeReportMetrics]
    shared_domains: list[str] = Field(default_factory=list)
    unique_domains_by_depth: dict[ResearchDepth, list[str]] = Field(default_factory=dict)
    fastest_depth: ResearchDepth | None = None
    most_sources_depth: ResearchDepth | None = None
    most_detailed_depth: ResearchDepth | None = None
    all_completed: bool = False
    any_active: bool = False


class ModeEvaluationItem(BaseModel):
    """Qualitative Einzelbewertung eines Modus durch das AI-Brain."""

    model_config = ConfigDict(frozen=True)

    depth: str
    score: int = Field(ge=1, le=10)
    strengths: list[str] = Field(default_factory=list)
    weaknesses: list[str] = Field(default_factory=list)
    best_use_case: str = ""


class BenchmarkVerdict(BaseModel):
    """Strukturiertes qualitatives Vergleichsurteil des AI-Brain über `Free` und `Paid`."""

    model_config = ConfigDict(frozen=True)

    headline: str
    recommended_mode: str
    executive_comparison: str
    key_differences: list[str] = Field(default_factory=list)
    mode_evaluations: list[ModeEvaluationItem] = Field(default_factory=list)


def parse_benchmark_verdict(raw_json: str) -> BenchmarkVerdict | None:
    """Parst ein gespeichertes Benchmark-Urteil defensiv ohne Exceptions."""
    cleaned = (raw_json or "").strip()
    if not cleaned:
        return None
    try:
        return BenchmarkVerdict.model_validate_json(cleaned)
    except ValueError:
        return None
