"""Quantitative Kennzahlen-Analyse und qualitativer AI-Brain-Vergleich über beide Modi (`Free` vs. `Paid`)."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from datetime import datetime
from urllib.parse import urlparse

from src.domain.benchmark_models import (
    BENCHMARK_DEPTHS,
    BenchmarkRun,
    BenchmarkVerdict,
    ModeComparisonSummary,
    ModeReportMetrics,
)
from src.domain.enums import JobStatus, ResearchDepth
from src.domain.models import ResearchJob, ResearchReport, SourceCitation
from src.research.brain_gateway import (
    ResearchLLMGateway,
    create_research_gateway,
    filter_supported_kwargs,
)

_LINK_RE = re.compile(r"\[([^\]]{1,500})\]\(([^)\s]{1,2048})\)")
_WORD_RE = re.compile(r"\b[0-9A-Za-zÄÖÜäöüß]+\b")
_HEADING_RE = re.compile(r"^\s*#{2,3}\s+(.+?)\s*$", re.MULTILINE)
_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*(?:\s*:?-{3,}:?\s*\|?)?\s*$")
_NUMERIC_FACT_RE = re.compile(
    r"(?:"
    r"\d+(?:[.,]\d+)?\s*(?:€|\$|EUR|USD|%|★|km|m|min|Std\.?|Jahre?)"
    r"|\d+[.,]\d+\s*/\s*5"
    r")"
)
_IGNORED_HEADINGS = frozenset({"quellen", "sources", "inhaltsverzeichnis", "table of contents"})
_ACTIVE_STATUSES = frozenset({JobStatus.QUEUED, JobStatus.RUNNING})


def _extract_unique_domains(citations: Sequence[SourceCitation]) -> list[str]:
    """Extrahiert deduplizierte Domains aus Zitaten unter Beibehaltung der Reihenfolge."""
    domains: list[str] = []
    seen: set[str] = set()
    for citation in citations:
        host = (urlparse(citation.url).hostname or "").lower()
        if host.startswith("www."):
            host = host[4:]
        if host and host not in seen:
            seen.add(host)
            domains.append(host)
    return domains


def _count_words(markdown_text: str) -> int:
    """Zählt Wörter im Bericht ohne URL-Rauschen aus Markdown-Links."""
    plain = _LINK_RE.sub(r"\1", markdown_text)
    return len(_WORD_RE.findall(plain))


def _count_sections(markdown_text: str) -> int:
    """Zählt inhaltliche Unterabschnitte (H2/H3) ohne Literaturverzeichnis."""
    count = 0
    for match in _HEADING_RE.finditer(markdown_text):
        heading = match.group(1).strip().lower()
        if heading not in _IGNORED_HEADINGS:
            count += 1
    return count


def _count_tables_and_rows(markdown_text: str) -> tuple[int, int]:
    """Zählt Markdown-Tabellen und deren Datenzeilen unabhängig von der UI-Schicht."""
    lines = markdown_text.splitlines()
    table_count = 0
    row_count = 0
    idx = 0
    while idx < len(lines) - 1:
        line = lines[idx].strip()
        next_line = lines[idx + 1].strip()
        if "|" in line and _TABLE_SEP_RE.match(next_line):
            table_count += 1
            idx += 2
            while idx < len(lines):
                row = lines[idx].strip()
                if not row or "|" not in row or row.startswith("#"):
                    break
                row_count += 1
                idx += 1
            continue
        idx += 1
    return table_count, row_count


def _count_inline_links(markdown_text: str) -> int:
    """Zählt verlinkte HTTP(S)-Verweise direkt im Berichtstext."""
    return sum(
        1
        for m in _LINK_RE.finditer(markdown_text)
        if m.group(2).strip().lower().startswith(("http://", "https://"))
    )


def _count_numeric_facts(markdown_text: str) -> int:
    """Zählt konkrete Zahlenfakten wie Preise, Bewertungen, Prozentwerte und Einheiten."""
    plain = _LINK_RE.sub(r"\1", markdown_text)
    return len(_NUMERIC_FACT_RE.findall(plain))


def _resolve_duration_seconds(job: ResearchJob | None, report: ResearchReport | None) -> int:
    report_dur = report.duration_seconds if (report is not None and report.duration_seconds > 0) else 0
    wall_dur = 0
    if job is not None and job.started_at and job.completed_at:
        try:
            start_dt = datetime.fromisoformat(job.started_at.replace("Z", "+00:00"))
            end_dt = datetime.fromisoformat(job.completed_at.replace("Z", "+00:00"))
            diff = int((end_dt - start_dt).total_seconds())
            if diff > 0:
                wall_dur = diff
        except (ValueError, TypeError):
            pass
    if report_dur > 0 and wall_dur > 0:
        return max(report_dur, wall_dur)
    return report_dur or wall_dur


def format_cost_usd(
    cost_usd: float | None,
    *,
    depth: ResearchDepth | None = None,
) -> str:
    """Formatiert gemessene AI-Brain-Kosten in USD präzise und ohne unnötigen Ballast."""
    if cost_usd is None:
        return "$0.00" if depth == ResearchDepth.FREE else "k. A."
    if cost_usd <= 0.0:
        return "$0.00"
    if cost_usd < 0.0001:
        return "<$0.0001"
    if cost_usd < 0.10:
        return f"${cost_usd:.4f}"
    return f"${cost_usd:.2f}"


def format_token_pair(input_tokens: int, output_tokens: int) -> str:
    """Formatiert Input-/Output-Tokenzahlen kompakt für die Vergleichsmatrix."""
    if input_tokens <= 0 and output_tokens <= 0:
        return "k. A."

    def _compact(count: int) -> str:
        if count >= 1000:
            return f"{count / 1000:.1f}k"
        return str(count)

    return f"{_compact(input_tokens)} / {_compact(output_tokens)}"


def compute_mode_metrics(
    depth: ResearchDepth,
    job: ResearchJob | None,
    report: ResearchReport | None,
) -> ModeReportMetrics:
    """Berechnet alle quantitativen Vergleichskennzahlen für einen Modus."""
    status = job.status if job is not None else JobStatus.FAILED
    job_id = job.id if job is not None else (report.job_id if report is not None else "")
    progress = job.progress_percent if job is not None else (100 if report is not None else 0)
    status_msg = job.status_message if job is not None else ""
    duration = _resolve_duration_seconds(job, report)

    if report is None:
        return ModeReportMetrics(
            depth=depth,
            job_id=job_id,
            status=status,
            progress_percent=progress,
            status_message=status_msg,
            duration_seconds=duration,
        )

    md = report.content_markdown
    table_count, row_count = _count_tables_and_rows(md)
    domains = _extract_unique_domains(report.citations)
    return ModeReportMetrics(
        depth=depth,
        job_id=job_id,
        status=status if job is not None else JobStatus.COMPLETED,
        progress_percent=100,
        status_message=status_msg,
        duration_seconds=duration,
        estimated_cost_usd=report.estimated_cost_usd,
        input_tokens=report.input_tokens,
        output_tokens=report.output_tokens,
        thought_tokens=report.thought_tokens,
        word_count=_count_words(md),
        section_count=_count_sections(md),
        table_count=table_count,
        table_row_count=row_count,
        source_count=len(report.citations),
        unique_domain_count=len(domains),
        inline_link_count=_count_inline_links(md),
        numeric_fact_count=_count_numeric_facts(md),
        takeaway_count=len(report.key_takeaways),
        unique_domains=domains,
    )


def build_comparison_summary(
    jobs_by_depth: dict[ResearchDepth, ResearchJob | None],
    reports_by_depth: dict[ResearchDepth, ResearchReport | None],
) -> ModeComparisonSummary:
    """Aggregiert Kennzahlen, Bestwerte und Domain-Überschneidungen über beide Modi (`Free` & `Paid`)."""
    metrics_by_depth = {
        depth: compute_mode_metrics(depth, jobs_by_depth.get(depth), reports_by_depth.get(depth))
        for depth in BENCHMARK_DEPTHS
    }

    domain_freq: Counter[str] = Counter()
    for m in metrics_by_depth.values():
        domain_freq.update(m.unique_domains)

    shared_domains = sorted(d for d, count in domain_freq.items() if count >= 2)
    shared_set = set(shared_domains)
    unique_by_depth = {
        depth: [d for d in metrics_by_depth[depth].unique_domains if d not in shared_set]
        for depth in BENCHMARK_DEPTHS
    }

    completed = [
        m
        for m in metrics_by_depth.values()
        if m.status == JobStatus.COMPLETED and reports_by_depth.get(m.depth) is not None
    ]
    fastest_depth = (
        min(completed, key=lambda m: (m.duration_seconds if m.duration_seconds > 0 else 10**9)).depth
        if completed
        else None
    )
    most_sources_depth = (
        max(completed, key=lambda m: (m.source_count, m.unique_domain_count)).depth
        if completed
        else None
    )
    most_detailed_depth = (
        max(completed, key=lambda m: (m.numeric_fact_count, m.word_count)).depth
        if completed
        else None
    )

    all_completed = len(completed) == len(BENCHMARK_DEPTHS)
    any_active = any(m.status in _ACTIVE_STATUSES for m in metrics_by_depth.values())

    return ModeComparisonSummary(
        metrics_by_depth=metrics_by_depth,
        shared_domains=shared_domains,
        unique_domains_by_depth=unique_by_depth,
        fastest_depth=fastest_depth,
        most_sources_depth=most_sources_depth,
        most_detailed_depth=most_detailed_depth,
        all_completed=all_completed,
        any_active=any_active,
    )


def evaluate_benchmark_with_ai_brain(
    run: BenchmarkRun,
    reports_by_depth: dict[ResearchDepth, ResearchReport],
    summary: ModeComparisonSummary,
    *,
    gateway: ResearchLLMGateway | None = None,
) -> BenchmarkVerdict:
    """Erstellt über das zentrale AI-Brain ein strukturiertes qualitatives Urteil beider Modi (`Free` vs. `Paid`)."""
    missing = [d.value for d in BENCHMARK_DEPTHS if d not in reports_by_depth]
    if missing:
        raise ValueError(f"Für den KI-Vergleich fehlen abgeschlossene Berichte für: {', '.join(missing)}")

    lang_label = "Deutsch" if run.language == "de" else "English"
    sys_instruction = (
        f"Du bist ein strenger, objektiver Research-Quality-Auditor. Antworte auf {lang_label}. "
        "Bewerte die beiden Berichte (free, paid) faktenbasiert hinsichtlich Detailtiefe, "
        "Quellenqualität, Struktur, konkreter Zahlen/Preise/Bewertungen und Preis-Zeit-Nutzen. "
        "Vermeide Floskeln, Fülltext und Gedankenstriche (keine Em-Dashes)."
    )

    blocks: list[str] = []
    for depth in BENCHMARK_DEPTHS:
        m = summary.metrics_by_depth[depth]
        rep = reports_by_depth[depth]
        cost_label = format_cost_usd(m.estimated_cost_usd, depth=depth)
        blocks.append(
            f"=== MODUS: {depth.value} ===\n"
            f"Laufzeit: {m.duration_seconds}s | Kosten: {cost_label} | Wörter: {m.word_count} | Quellen: {m.source_count} "
            f"({m.unique_domain_count} Domains) | Harte Fakten: {m.numeric_fact_count} | Tabellen: {m.table_count}\n"
            f"Titel: {rep.title}\n"
            f"Kurzfazit: {rep.executive_summary}\n"
            f"Bericht (Auszug bis 4500 Zeichen):\n{rep.content_markdown[:4500]}"
        )

    prompt = (
        f"Thema: {run.topic}\n"
        f"Fokus-Vorgaben: {run.focus_instructions or 'Keine'}\n"
        f"Format: {run.report_format}\n\n"
        + "\n\n".join(blocks)
        + "\n\nAufgabe:\n"
        "1. `headline`: Kurze, präzise Kernaussage des Vergleichs.\n"
        "2. `recommended_mode`: Genau einer von `free` oder `paid` als bester Gesamtsieger für dieses Thema.\n"
        "3. `executive_comparison`: 2-3 prägnante Sätze zum direkten Qualitäts-, Kosten- und Geschwindigkeitsvergleich.\n"
        "4. `key_differences`: 3-5 konkrete, beobachtete Unterschiede zwischen beiden Ausgaben (`free` vs. `paid`).\n"
        "5. `mode_evaluations`: Exakt 2 Einträge (`free`, `paid`) mit Score 1-10, 2-3 Stärken, 1-2 Schwächen und `best_use_case`."
    )

    owns_gateway = gateway is None
    active_gw = gateway if gateway is not None else create_research_gateway(tier="paid", language=run.language)
    try:
        return active_gw.generate_structured(
            prompt=prompt,
            system_instruction=sys_instruction,
            schema_cls=BenchmarkVerdict,
            **filter_supported_kwargs(active_gw.generate_structured, {"task": "plan"}),
        )
    finally:
        if owns_gateway and hasattr(active_gw, "close"):
            active_gw.close()
