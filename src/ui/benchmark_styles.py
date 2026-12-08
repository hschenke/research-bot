"""Statisches Designsystem für die 3-Modi-Benchmark-Seite (Gemini Frontend Design)."""

from __future__ import annotations

_BENCHMARK_CSS = """
<style>
  @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=Plus+Jakarta+Sans:wght@600;700&display=swap');

  :root {
      --bm-bg: #f8fafc;
      --bm-surface: #ffffff;
      --bm-surface-subtle: #f1f5f9;
      --bm-border: #e2e8f0;
      --bm-ink: #0f172a;
      --bm-ink-muted: #475569;
      --bm-fast-accent: #0f766e;
      --bm-fast-bar: #14b8a6;
      --bm-fast-tint: #f0fdfa;
      --bm-standard-accent: #1d4ed8;
      --bm-standard-bar: #2563eb;
      --bm-standard-tint: #eff6ff;
      --bm-deep-accent: #4338ca;
      --bm-deep-bar: #4f46e5;
      --bm-deep-tint: #eef2ff;
      --bm-text-heading: 1.125rem;
      --bm-text-body: 0.9375rem;
      --bm-text-sm: 0.8125rem;
  }

  .bm-header {
      margin: 0.2rem 0 1.25rem 0;
  }
  .bm-title {
      font-family: 'Plus Jakarta Sans', 'Inter', sans-serif !important;
      font-size: clamp(1.65rem, 2.5vw, 2.15rem) !important;
      font-weight: 700 !important;
      letter-spacing: -0.03em !important;
      line-height: 1.15 !important;
      color: var(--bm-ink) !important;
      margin: 0 0 0.45rem 0 !important;
      padding: 0 !important;
  }
  .bm-subtitle {
      font-family: 'Inter', sans-serif;
      font-size: var(--bm-text-body);
      line-height: 1.5;
      color: var(--bm-ink-muted);
      max-width: 65ch;
      margin: 0;
  }

  .bm-section-title {
      font-family: 'Plus Jakarta Sans', 'Inter', sans-serif !important;
      font-size: var(--bm-text-heading) !important;
      font-weight: 700 !important;
      letter-spacing: -0.015em !important;
      color: var(--bm-ink) !important;
      margin: 1.5rem 0 0.75rem 0 !important;
      padding: 0 !important;
  }

  .bm-mode-grid {
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 1rem;
      margin: 0.75rem 0 1.25rem 0;
  }
  .bm-mode-col {
      background: var(--bm-surface);
      border: 1px solid var(--bm-border);
      border-top-width: 3px;
      border-radius: 10px;
      padding: 1rem 1.1rem;
      font-family: 'Inter', sans-serif;
      font-variant-numeric: tabular-nums;
      transition: border-color 180ms cubic-bezier(0.22, 1, 0.36, 1), transform 180ms cubic-bezier(0.22, 1, 0.36, 1);
  }
  .bm-mode-col:hover {
      transform: translateY(-1px);
  }
  .bm-mode-fast { border-top-color: var(--bm-fast-bar); }
  .bm-mode-standard { border-top-color: var(--bm-standard-bar); }
  .bm-mode-deep { border-top-color: var(--bm-deep-bar); }

  .bm-mode-head {
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 0.5rem;
      margin-bottom: 0.75rem;
  }
  .bm-mode-name {
      font-family: 'Plus Jakarta Sans', 'Inter', sans-serif;
      font-size: var(--bm-text-heading);
      font-weight: 700;
      color: var(--bm-ink);
  }
  .bm-mode-status {
      font-size: var(--bm-text-sm);
      font-weight: 600;
  }
  .bm-mode-fast .bm-mode-status { color: var(--bm-fast-accent); }
  .bm-mode-standard .bm-mode-status { color: var(--bm-standard-accent); }
  .bm-mode-deep .bm-mode-status { color: var(--bm-deep-accent); }

  .bm-kv-row {
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      padding: 0.35rem 0;
      border-top: 1px solid var(--bm-surface-subtle);
      font-size: var(--bm-text-body);
  }
  .bm-kv-label {
      color: var(--bm-ink-muted);
      font-size: var(--bm-text-sm);
  }
  .bm-kv-val {
      font-weight: 600;
      color: var(--bm-ink);
      font-variant-numeric: tabular-nums;
  }

  .bm-bar-wrap {
      margin-top: 0.65rem;
      padding-top: 0.6rem;
      border-top: 1px solid var(--bm-surface-subtle);
  }
  .bm-bar-label {
      display: flex;
      justify-content: space-between;
      font-size: var(--bm-text-sm);
      color: var(--bm-ink-muted);
      margin-bottom: 0.25rem;
  }
  .bm-bar-track {
      width: 100%;
      height: 6px;
      border-radius: 999px;
      background: var(--bm-surface-subtle);
      overflow: hidden;
  }
  .bm-bar-fill {
      height: 100%;
      border-radius: 999px;
      transition: width 220ms cubic-bezier(0.22, 1, 0.36, 1);
  }
  .bm-mode-fast .bm-bar-fill { background: var(--bm-fast-bar); }
  .bm-mode-standard .bm-bar-fill { background: var(--bm-standard-bar); }
  .bm-mode-deep .bm-bar-fill { background: var(--bm-deep-bar); }

  .bm-matrix-wrap {
      width: 100%;
      overflow-x: auto;
      border: 1px solid var(--bm-border);
      border-radius: 10px;
      background: var(--bm-surface);
      margin: 0.5rem 0 1.25rem 0;
  }
  .bm-matrix {
      width: 100%;
      border-collapse: collapse;
      font-family: 'Inter', sans-serif;
      font-size: var(--bm-text-body);
      font-variant-numeric: tabular-nums;
      text-align: left;
  }
  .bm-matrix th {
      padding: 0.7rem 0.9rem;
      font-size: var(--bm-text-sm);
      font-weight: 600;
      color: var(--bm-ink);
      background: var(--bm-surface-subtle);
      border-bottom: 1px solid var(--bm-border);
      white-space: nowrap;
  }
  .bm-matrix td {
      padding: 0.65rem 0.9rem;
      color: var(--bm-ink);
      border-bottom: 1px solid var(--bm-surface-subtle);
      vertical-align: middle;
  }
  .bm-matrix tbody tr:last-child td {
      border-bottom: none;
  }
  .bm-cell-best {
      font-weight: 700;
      color: var(--bm-standard-accent);
  }

  .bm-verdict-box {
      background: var(--bm-surface);
      border: 1px solid var(--bm-border);
      border-left: 4px solid var(--bm-standard-bar);
      border-radius: 10px;
      padding: 1.15rem 1.25rem;
      margin: 0.65rem 0 1.25rem 0;
      font-family: 'Inter', sans-serif;
  }
  .bm-verdict-fast { border-left-color: var(--bm-fast-bar); background: var(--bm-fast-tint); }
  .bm-verdict-standard { border-left-color: var(--bm-standard-bar); background: var(--bm-standard-tint); }
  .bm-verdict-deep { border-left-color: var(--bm-deep-bar); background: var(--bm-deep-tint); }

  .bm-verdict-headline {
      font-family: 'Plus Jakarta Sans', 'Inter', sans-serif;
      font-size: var(--bm-text-heading);
      font-weight: 700;
      color: var(--bm-ink);
      margin: 0 0 0.45rem 0;
  }
  .bm-verdict-copy {
      font-size: var(--bm-text-body);
      line-height: 1.55;
      color: var(--bm-ink);
      max-width: 65ch;
      margin: 0 0 0.75rem 0;
  }
  .bm-diff-list {
      margin: 0 0 0.9rem 1.1rem;
      padding: 0;
      font-size: var(--bm-text-body);
      line-height: 1.5;
      color: var(--bm-ink);
      max-width: 65ch;
  }
  .bm-diff-list li {
      margin-bottom: 0.25rem;
  }

  .bm-eval-grid {
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 0.9rem;
      margin-top: 0.75rem;
  }
  .bm-eval-card {
      background: var(--bm-surface);
      border: 1px solid var(--bm-border);
      border-radius: 8px;
      padding: 0.85rem 0.95rem;
      font-size: var(--bm-text-body);
  }
  .bm-eval-head {
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      margin-bottom: 0.45rem;
      font-weight: 700;
      color: var(--bm-ink);
  }
  .bm-eval-score {
      font-variant-numeric: tabular-nums;
      font-size: var(--bm-text-body);
  }
  .bm-eval-list {
      margin: 0.25rem 0 0.55rem 1.05rem;
      padding: 0;
      font-size: var(--bm-text-body);
      line-height: 1.45;
      color: var(--bm-ink);
  }
  .bm-eval-use {
      font-size: var(--bm-text-sm);
      color: var(--bm-ink-muted);
      margin: 0;
  }

  .bm-domain-grid {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 0.85rem;
      margin: 0.5rem 0 1.25rem 0;
  }
  .bm-domain-col {
      background: var(--bm-surface);
      border: 1px solid var(--bm-border);
      border-radius: 8px;
      padding: 0.85rem 1rem;
  }
  .bm-domain-col h4 {
      font-family: 'Plus Jakarta Sans', 'Inter', sans-serif;
      font-size: var(--bm-text-body);
      font-weight: 700;
      color: var(--bm-ink);
      margin: 0 0 0.45rem 0;
  }
  .bm-domain-list {
      margin: 0;
      padding-left: 1.05rem;
      font-size: var(--bm-text-sm);
      line-height: 1.5;
      color: var(--bm-ink-muted);
      overflow-wrap: anywhere;
      word-break: normal;
  }

  /* Echte 3-Spalten-Darstellung für nebeneinander verglichene Berichte ohne Horizontal-Overflow */
  div[data-testid="stHorizontalBlock"]:has(.bm-report-pane) {
      display: grid !important;
      grid-template-columns: repeat(3, minmax(0, 1fr)) !important;
      gap: 1rem !important;
      align-items: start !important;
  }
  div[data-testid="stHorizontalBlock"]:has(.bm-report-pane) > div[data-testid="stColumn"] {
      width: 100% !important;
      min-width: 0 !important;
      max-width: 100% !important;
  }
  .bm-report-pane {
      display: block;
      width: 100%;
      min-width: 0;
      margin-bottom: 0.35rem;
  }
  .bm-report-pane-title {
      font-family: 'Plus Jakarta Sans', 'Inter', sans-serif !important;
      font-size: var(--bm-text-heading) !important;
      font-weight: 700 !important;
      color: var(--bm-ink) !important;
      margin: 0 0 0.25rem 0 !important;
      overflow-wrap: break-word;
  }
  .bm-report-pane-summary {
      font-size: var(--bm-text-sm);
      line-height: 1.45;
      color: var(--bm-ink-muted);
      margin: 0;
      overflow-wrap: break-word;
  }

  @media (max-width: 900px) {
      .bm-mode-grid,
      .bm-eval-grid {
          grid-template-columns: 1fr;
      }
      div[data-testid="stHorizontalBlock"]:has(.bm-report-pane) {
          grid-template-columns: 1fr !important;
      }
  }
  @media (max-width: 640px) {
      .bm-domain-grid {
          grid-template-columns: 1fr;
      }
  }
  @media (prefers-reduced-motion: reduce) {
      .bm-mode-col,
      .bm-bar-fill {
          transition: none !important;
          transform: none !important;
      }
  }
</style>
"""


def get_benchmark_css() -> str:
    """Gibt das konstante Designsystem-CSS für die Benchmark-Seite zurück."""
    return _BENCHMARK_CSS
