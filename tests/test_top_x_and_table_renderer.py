"""Tests für Top-X Erkennung, automatische Tabellen-Generierung und interaktives Tabellen-Rendering."""

from __future__ import annotations

import pandas as pd
from src.config.domain_loader import load_default_domain_config
from src.domain.enums import ResearchDepth
from src.domain.models import ResearchJob, ResearchPlan, SubTopicPlan
from src.research.synthesizer import _build_synthesis_prompts
from src.research.table_extractor import auto_generate_top_x_table
from src.ui.table_glossary import decorate_cell_with_tooltips
from src.ui.table_renderer import (
    _apply_compact_column_filter,
    _build_html_table,
    _clean_cell_content,
    _sort_dataframe,
    is_markdown_separator_row,
    is_markdown_table_row,
    parse_markdown_table,
    split_markdown_by_tables,
)


def test_is_top_x_query_detection() -> None:
    cfg = load_default_domain_config()
    assert cfg.is_top_x_query("Top 10 KI Tools 2026")
    assert cfg.is_top_x_query("top 5 Python Frameworks")
    assert cfg.is_top_x_query("Top-10 Cloud Provider")
    assert cfg.is_top_x_query("die besten 10 Grafikkarten")
    assert cfg.is_top_x_query("best 3 LLMs für Entwickler")
    assert cfg.is_top_x_query("Ranking der schnellsten Programmiersprachen")
    assert cfg.is_top_x_query("Vergleichstabelle SQL vs NoSQL")
    assert cfg.is_top_x_query("Allgemeines Thema", focus_instructions="Bitte Top 5 auflisten")

    assert not cfg.is_top_x_query("Einführung in Quantencomputing")
    assert not cfg.is_top_x_query("Wie funktioniert Photosynthese?")


def test_synthesizer_prompts_inject_top_x_table_mandate() -> None:
    cfg = load_default_domain_config()
    job = ResearchJob(
        id="job-top-x-1",
        topic="Top 10 Vektor-Datenbanken",
        depth=ResearchDepth.STANDARD,
        report_format="compact",
    )
    plan = ResearchPlan(
        normalized_title="Top 10 Vektordatenbanken",
        objective_summary="Vergleich der besten Vektor-DBs.",
        subtopics=[
            SubTopicPlan(
                index=1,
                title="Vektor-Datenbanken Vergleich",
                guiding_question="Welche Vektor-DBs sind führend?",
                search_queries=["Vektor DBs Vergleich"],
            )
        ],
    )
    profile = cfg.get_depth_profile(ResearchDepth.STANDARD)
    _sys, user, _omit = _build_synthesis_prompts(
        job=job,
        plan=plan,
        findings=[],
        baseline_markdown="",
        active_profile=profile,
        cfg=cfg,
    )

    assert "TOP-X / RANKING-VORGABE" in user
    assert "Markdown-Tabelle" in user


def test_markdown_table_parsing_splitting_and_cleaning() -> None:
    assert is_markdown_table_row("| Rang | Tool | Score |")
    assert not is_markdown_table_row("Hier ist nur Text mit | Pipe.")
    assert is_markdown_separator_row("| :--- | :---: | ---: |")
    assert not is_markdown_separator_row("| Rang | Tool | Score |")

    assert _clean_cell_content("**FastAPI**") == ("FastAPI", None)
    assert _clean_cell_content("[Docs](https://fastapi.tiangolo.com)") == (
        "https://fastapi.tiangolo.com",
        "Docs",
    )

    doc = (
        "# Einleitung\n\nText.\n\n"
        "| Rang | Tool | Score | Link |\n"
        "|---|---|---|---|\n"
        "| 1 | **Tool A** | 9.8 | [Site](https://example.com/a) |\n"
        "| 10 | Tool B | 8.2 | https://example.com/b |\n\n"
        "## Fazit\nEnde."
    )
    blocks = split_markdown_by_tables(doc)
    assert [b[0] for b in blocks] == ["text", "table", "text"]

    parsed = parse_markdown_table(blocks[1][1])
    assert parsed is not None
    df, configs = parsed
    assert pd.api.types.is_integer_dtype(df["Rang"])
    assert pd.api.types.is_float_dtype(df["Score"])
    assert "Link" in configs
    assert df["Tool"].iloc[0] == "Tool A"


def test_auto_generate_top_x_table_and_compact_column_filter() -> None:
    bullet_markdown = (
        "## 1. Top-Auswahl der Strände\n\n"
        "* **Playa de San Juan (Alicante):** Urbaner Hauptstrand mit starken Beachbreak-Wellen (2.0 m) für fortgeschrittene Surfer ([Surfline](https://surfline.com)).\n"
        "* **Playa de Guardamar:** Exponierte Wellen bis 2.5 m für Experten ([Windfinder](https://windfinder.com)).\n\n"
        "## 2. Wetterbedingungen\n- Starker Wind im Winter."
    )
    table = auto_generate_top_x_table(bullet_markdown)
    assert table is not None
    assert "| Rang | Strand / Spot | Ort | Wellenhöhe max. (m) | Wellentyp | Level | Beste Saison |" in table
    assert "| 1 | Playa de San Juan | Alicante | 2.0 |" in table
    assert "| 2 | Playa de Guardamar | - | 2.5 |" in table
    assert "Quelle" not in table

    df_raw = pd.DataFrame({
        "Rang": [1],
        "Spot": ["Playa San Juan"],
        "Ort": ["Alicante"],
        "Welle": [2.0],
        "Typ": ["Beachbreak"],
        "Level": ["Level 2"],
        "Saison": ["Herbst"],
        "Wind": ["Levante"],
        "Quelle": ["https://surfline.com"],
    })
    filtered = _apply_compact_column_filter(df_raw, table_idx=1)
    assert "Quelle" not in filtered.columns
    assert "Wind" not in filtered.columns
    assert "Spot" in filtered.columns


def test_table_sorting_tooltips_and_html_rendering() -> None:
    dec_bb = decorate_cell_with_tooltips("Beachbreak (Offen)")
    assert "surf-tip-icon" in dec_bb
    assert "Sandbank" in dec_bb
    assert dec_bb.startswith("Beachbreak <span class=")
    assert decorate_cell_with_tooltips("Alicante") == "Alicante"

    df = pd.DataFrame({
        "Rang": [1, 2, 3],
        "Strand": ["San Juan", "Guardamar", "Levante"],
        "Wellenhöhe max. (m)": [2.0, 2.5, 1.8],
        "Wellentyp": ["Beachbreak", "A-Frames", "Sanfte Wellen"],
    })
    sorted_df = _sort_dataframe(df, "Wellenhöhe max. (m)", "desc")
    assert list(sorted_df["Strand"]) == ["Guardamar", "San Juan", "Levante"]

    html_output = _build_html_table(
        df=sorted_df,
        url_columns=set(),
        sort_col="Wellenhöhe max. (m)",
        sort_dir="desc",
        job_id="job_test_123",
    )
    assert '<table class="surf-tbl">' in html_output
    assert "surf-sort-arrow" in html_output
    assert "surf-tip-icon" in html_output
    assert "2.50 m" in html_output


def test_table_preserves_clickable_inline_links_link_column_prices_and_sorts_missing_last() -> None:
    lines = [
        "| Restaurant | Bewertung | Ø-Preis (€) | Adresse | Link |",
        "|---|---|---|---|---|",
        "| [Lang Van](https://langvan.de) | k. A. | k. A. | Hönower Str. 10 | [Maps](https://maps.example.org/lv) |",
        "| [AN LA NO](https://anlano.de) | 4,7 ★ (184) | 15 | Hönower Str. 62 | [Web](https://anlano.de) |",
        "| [Böser Link](javascript:alert(1)) | 4,5 ★ (90) | 12–18 | Alt-Mahlsdorf 5 | https://example.org/ok |",
    ]
    parsed = parse_markdown_table(lines)
    assert parsed is not None
    df, _configs = parsed

    # Link-Spalte bleibt erhalten (nur reine Quelle/Ref-Spalten werden ausgeblendet)
    filtered = _apply_compact_column_filter(df)
    assert "Link" in filtered.columns

    # Sortierung nach Bewertung absteigend: echte Bewertungen oben, k. A. ganz unten!
    sorted_df = _sort_dataframe(filtered, "Bewertung", "desc")
    assert sorted_df["Restaurant"].iloc[0].startswith("[AN LA NO]")
    assert sorted_df["Restaurant"].iloc[-1].startswith("[Lang Van]")

    html_out = _build_html_table(
        df=sorted_df,
        url_columns={"Link"},
        sort_col="Bewertung",
        sort_dir="desc",
        job_id="job_rest_1",
    )
    assert '<a href="https://anlano.de" target="_blank" rel="noopener noreferrer">AN LA NO</a>' in html_out
    assert '<a href="https://maps.example.org/lv" target="_blank" rel="noopener noreferrer">Maps</a>' in html_out
    assert '<a href="https://example.org/ok" target="_blank" rel="noopener noreferrer">🔗 Link</a>' in html_out
    assert "javascript:" not in html_out
    assert "15 €" in html_out
    assert "12–18 €" in html_out
