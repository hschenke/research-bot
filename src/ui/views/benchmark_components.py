"""Wiederverwendbare UI-Komponenten für die 2-Modi-Benchmark-Vergleichsansicht (`Free` vs. `Paid`)."""

from __future__ import annotations

import html

import streamlit as st

from src.domain.benchmark_models import (
    BENCHMARK_DEPTHS,
    BenchmarkRun,
    BenchmarkVerdict,
    ModeComparisonSummary,
    ModeReportMetrics,
)
from src.domain.domain_config import DomainConfig
from src.domain.enums import JobStatus, ResearchDepth
from src.domain.models import ResearchJob, ResearchReport
from src.notifications.email_renderer import format_duration_human
from src.research.mode_comparator import format_cost_usd, format_token_pair
from src.ui.table_renderer import render_markdown_with_interactive_tables

_STATUS_LABELS: dict[JobStatus, str] = {
    JobStatus.QUEUED: "Queued",
    JobStatus.RUNNING: "Running",
    JobStatus.COMPLETED: "Done",
    JobStatus.FAILED: "Failed",
    JobStatus.CANCELLED: "Cancelled",
}

_MODE_TITLES: dict[ResearchDepth, str] = {
    ResearchDepth.FREE: "Free",
    ResearchDepth.PAID: "Paid",
}


def render_benchmark_header() -> None:
    """Rendert den direkten Seitentitel ohne dekorative Badges oder Eyebrow-Labels."""
    st.markdown(
        '<div class="bm-header">'
        '<h1 class="bm-title">AI-Brain Modus-Vergleich</h1>'
        '<p class="bm-subtitle">'
        "Ein Thema parallel in Free und Paid ausführen und Laufzeit, Kosten, "
        "Quellen sowie Detailtiefe vergleichen."
        "</p>"
        "</div>",
        unsafe_allow_html=True,
    )


def _format_cost_cell(metrics: ModeReportMetrics) -> str:
    if metrics.status != JobStatus.COMPLETED and metrics.estimated_cost_usd is None:
        return "–"
    return format_cost_usd(metrics.estimated_cost_usd, depth=metrics.depth)


def _format_duration_cell(metrics: ModeReportMetrics) -> str:
    if metrics.duration_seconds <= 0:
        return "k. A." if metrics.status == JobStatus.COMPLETED else f"{metrics.progress_percent} %"
    return format_duration_human(metrics.duration_seconds)


def _compute_pct(value: int, maximum: int) -> int:
    if maximum <= 0 or value <= 0:
        return 0
    return max(6, min(100, int((value / maximum) * 100)))


def render_mode_overview_cards(
    summary: ModeComparisonSummary,
    jobs_by_depth: dict[ResearchDepth, ResearchJob | None],
    cfg: DomainConfig,
) -> None:
    """Rendert die beiden gleichgewichteten Modus-Karten (`Free` & `Paid`) mit kompakten Kennzahlen."""
    _ = cfg
    max_words = max((m.word_count for m in summary.metrics_by_depth.values()), default=0)
    max_sources = max((m.source_count for m in summary.metrics_by_depth.values()), default=0)

    cards: list[str] = ['<div class="bm-mode-grid">']
    for depth in BENCHMARK_DEPTHS:
        m = summary.metrics_by_depth[depth]
        job = jobs_by_depth.get(depth)
        status_label = _STATUS_LABELS.get(m.status, m.status.value)
        if m.status == JobStatus.RUNNING and job is not None:
            status_label = f"Running ({job.progress_percent} %)"

        word_pct = _compute_pct(m.word_count, max_words)
        src_pct = _compute_pct(m.source_count, max_sources)
        dur_text = html.escape(_format_duration_cell(m))
        cost_text = html.escape(_format_cost_cell(m))
        mode_css = depth.value

        cards.append(
            f'<div class="bm-mode-col bm-mode-{mode_css}">'
            f'<div class="bm-mode-head">'
            f'<span class="bm-mode-name">{html.escape(_MODE_TITLES[depth])}</span>'
            f'<span class="bm-mode-status">{html.escape(status_label)}</span>'
            f"</div>"
            f'<div class="bm-kv-row"><span class="bm-kv-label">Laufzeit</span><span class="bm-kv-val">{dur_text}</span></div>'
            f'<div class="bm-kv-row"><span class="bm-kv-label">Kosten</span><span class="bm-kv-val">{cost_text}</span></div>'
            f'<div class="bm-kv-row"><span class="bm-kv-label">Wörter</span><span class="bm-kv-val">{m.word_count}</span></div>'
            f'<div class="bm-kv-row"><span class="bm-kv-label">Quellen / Domains</span><span class="bm-kv-val">{m.source_count} / {m.unique_domain_count}</span></div>'
            f'<div class="bm-kv-row"><span class="bm-kv-label">Harte Fakten</span><span class="bm-kv-val">{m.numeric_fact_count}</span></div>'
            f'<div class="bm-kv-row"><span class="bm-kv-label">Tabellen (Zeilen)</span><span class="bm-kv-val">{m.table_count} ({m.table_row_count})</span></div>'
            f'<div class="bm-bar-wrap">'
            f'<div class="bm-bar-label"><span>Umfang</span><span>{m.word_count} W.</span></div>'
            f'<div class="bm-bar-track"><div class="bm-bar-fill" style="width:{word_pct}%"></div></div>'
            f"</div>"
            f'<div class="bm-bar-wrap">'
            f'<div class="bm-bar-label"><span>Quellenbreite</span><span>{m.source_count} Q.</span></div>'
            f'<div class="bm-bar-track"><div class="bm-bar-fill" style="width:{src_pct}%"></div></div>'
            f"</div>"
            f"</div>"
        )
    cards.append("</div>")
    st.markdown("".join(cards), unsafe_allow_html=True)


def render_comparison_matrix(summary: ModeComparisonSummary, cfg: DomainConfig) -> None:
    """Rendert die kompakte Vergleichstabelle mit Hervorhebung der jeweiligen Bestwerte."""
    _ = cfg
    st.markdown('<h2 class="bm-section-title">Kennzahlen im Direktvergleich</h2>', unsafe_allow_html=True)
    rows_spec: list[tuple[str, str, ResearchDepth | None]] = [
        ("Laufzeit", "duration", summary.fastest_depth),
        ("Kosten (USD)", "cost", None),
        ("Wortanzahl", "word_count", summary.most_detailed_depth),
        ("Verifizierte Quellen", "source_count", summary.most_sources_depth),
        ("Eindeutige Domains", "unique_domain_count", None),
        ("Inline-Links im Text", "inline_link_count", None),
        ("Harte Zahlen & Preise", "numeric_fact_count", summary.most_detailed_depth),
        ("Unterabschnitte", "section_count", None),
        ("Tabellen / Zeilen", "tables", None),
    ]
    if any(
        m.input_tokens > 0 or m.output_tokens > 0
        for m in summary.metrics_by_depth.values()
    ):
        rows_spec.insert(2, ("Tokens (In / Out)", "tokens", None))

    body_rows: list[str] = []
    for label, field_key, best_depth in rows_spec:
        cells: list[str] = [f"<td>{html.escape(label)}</td>"]
        for depth in BENCHMARK_DEPTHS:
            m = summary.metrics_by_depth[depth]
            if field_key == "duration":
                val_text = _format_duration_cell(m)
            elif field_key == "cost":
                val_text = _format_cost_cell(m)
            elif field_key == "tokens":
                val_text = format_token_pair(m.input_tokens, m.output_tokens)
            elif field_key == "tables":
                val_text = f"{m.table_count} ({m.table_row_count})"
            else:
                val_text = str(getattr(m, field_key))
            cls = ' class="bm-cell-best"' if best_depth == depth and m.status == JobStatus.COMPLETED else ""
            cells.append(f"<td{cls}>{html.escape(val_text)}</td>")
        body_rows.append(f"<tr>{''.join(cells)}</tr>")

    table_html = (
        '<div class="bm-matrix-wrap">'
        '<table class="bm-matrix">'
        "<thead><tr><th>Kennzahl</th><th>Free</th><th>Paid</th></tr></thead>"
        f"<tbody>{''.join(body_rows)}</tbody>"
        "</table></div>"
    )
    st.markdown(table_html, unsafe_allow_html=True)


def render_ai_verdict(verdict: BenchmarkVerdict) -> None:
    """Rendert die qualitative Bewertung durch das AI-Brain mit Scorecards pro Modus."""
    st.markdown('<h2 class="bm-section-title">AI-Brain Qualitätsurteil</h2>', unsafe_allow_html=True)
    rec = verdict.recommended_mode.strip().lower()
    rec_css = "free" if rec in {"free", "fast", "quick"} else "paid"
    rec_title = rec_css.capitalize()

    diffs_html = "".join(f"<li>{html.escape(item)}</li>" for item in verdict.key_differences)
    eval_cards: list[str] = []
    for item in verdict.mode_evaluations:
        mode_key = item.depth.strip().lower()
        if mode_key in {"free", "fast", "quick"}:
            title = "Free"
        elif mode_key in {"paid", "standard", "deep", "exhaustive"}:
            title = "Paid"
        else:
            title = item.depth
        strengths_li = "".join(f"<li>+ {html.escape(s)}</li>" for s in item.strengths)
        weaknesses_li = "".join(f"<li>- {html.escape(w)}</li>" for w in item.weaknesses)
        eval_cards.append(
            '<div class="bm-eval-card">'
            f'<div class="bm-eval-head"><span>{html.escape(title)}</span>'
            f'<span class="bm-eval-score">{item.score} / 10</span></div>'
            f'<ul class="bm-eval-list">{strengths_li}{weaknesses_li}</ul>'
            f'<p class="bm-eval-use"><strong>Einsatz:</strong> {html.escape(item.best_use_case)}</p>'
            "</div>"
        )

    verdict_html = (
        f'<div class="bm-verdict-box bm-verdict-{rec_css}">'
        f'<h3 class="bm-verdict-headline">{html.escape(verdict.headline)} (Empfehlung: {html.escape(rec_title)})</h3>'
        f'<p class="bm-verdict-copy">{html.escape(verdict.executive_comparison)}</p>'
        f'<ul class="bm-diff-list">{diffs_html}</ul>'
        f'<div class="bm-eval-grid">{"".join(eval_cards)}</div>'
        "</div>"
    )
    st.markdown(verdict_html, unsafe_allow_html=True)


def render_source_coverage(summary: ModeComparisonSummary) -> None:
    """Zeigt gemeinsame Domains sowie exklusive Quellen pro Modus."""
    st.markdown('<h2 class="bm-section-title">Quellenabdeckung und Überschneidung</h2>', unsafe_allow_html=True)
    columns_data: list[tuple[str, list[str]]] = [
        ("Gemeinsam genutzt", summary.shared_domains),
        ("Nur in Free", summary.unique_domains_by_depth.get(ResearchDepth.FREE, [])),
        ("Nur in Paid", summary.unique_domains_by_depth.get(ResearchDepth.PAID, [])),
    ]
    blocks: list[str] = ['<div class="bm-domain-grid">']
    for title, domains in columns_data:
        if domains:
            items = "".join(f"<li>{html.escape(d)}</li>" for d in domains[:12])
            extra = f"<li>+{len(domains) - 12} weitere</li>" if len(domains) > 12 else ""
            body = f'<ul class="bm-domain-list">{items}{extra}</ul>'
        else:
            body = '<p class="bm-eval-use">Keine</p>'
        blocks.append(f'<div class="bm-domain-col"><h4>{html.escape(title)} ({len(domains)})</h4>{body}</div>')
    blocks.append("</div>")
    st.markdown("".join(blocks), unsafe_allow_html=True)


def _render_single_report_pane(
    run_id: str,
    depth: ResearchDepth,
    report: ResearchReport | None,
    job: ResearchJob | None,
) -> None:
    label = _MODE_TITLES[depth]
    if report is None:
        status = job.status.value if job is not None else "fehlt"
        st.markdown('<div class="bm-report-pane"></div>', unsafe_allow_html=True)
        st.info(f"{label}: noch kein fertiger Bericht ({status}).")
        return

    summary_html = (
        f'<p class="bm-report-pane-summary">{html.escape(report.executive_summary)}</p>'
        if report.executive_summary
        else ""
    )
    st.markdown(
        f'<div class="bm-report-pane">'
        f'<h3 class="bm-report-pane-title">{html.escape(label)}: {html.escape(report.title)}</h3>'
        f"{summary_html}"
        f"</div>",
        unsafe_allow_html=True,
    )
    st.download_button(
        f"Markdown ({label})",
        data=report.content_markdown.encode("utf-8"),
        file_name=f"benchmark_{run_id}_{depth.value}.md",
        mime="text/markdown",
        key=f"bm_dl_{run_id}_{depth.value}",
    )
    with st.container(border=True):
        render_markdown_with_interactive_tables(
            report.content_markdown,
            job_id=report.job_id,
            active_tab="benchmark",
        )


def render_full_report_comparison(
    run: BenchmarkRun,
    jobs_by_depth: dict[ResearchDepth, ResearchJob | None],
    reports_by_depth: dict[ResearchDepth, ResearchReport | None],
) -> None:
    """Rendert die fertigen Berichte wahlweise nebeneinander oder in fokussierter Einzelansicht."""
    st.markdown('<h2 class="bm-section-title">Vollständige Berichte vergleichen</h2>', unsafe_allow_html=True)
    view_mode = st.segmented_control(
        "Darstellung",
        options=["Nebeneinander", "Einzelansicht"],
        default="Nebeneinander",
        key=f"bm_view_mode_{run.id}",
        label_visibility="collapsed",
    )

    if view_mode == "Einzelansicht":
        tab_free, tab_paid = st.tabs(["Free", "Paid"])
        for tab, depth in zip((tab_free, tab_paid), BENCHMARK_DEPTHS, strict=True):
            with tab:
                _render_single_report_pane(
                    run.id, depth, reports_by_depth.get(depth), jobs_by_depth.get(depth)
                )
        return

    cols = st.columns(2, gap="medium")
    for col, depth in zip(cols, BENCHMARK_DEPTHS, strict=True):
        with col:
            _render_single_report_pane(
                run.id, depth, reports_by_depth.get(depth), jobs_by_depth.get(depth)
            )
