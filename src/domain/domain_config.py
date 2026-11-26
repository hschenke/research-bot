"""Typisierte, unveränderliche Datenmodelle für die gesamte editierbare Fach- & Prompt-Logik."""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field

from src.domain.enums import ResearchDepth
from src.domain.models import DepthProfile


class ProcessingLimitsConfig(BaseModel):
    """Konfigurierbare Kontext- und Abfragelimits."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    max_search_queries_per_subtopic: int = Field(default=2, ge=1, le=6)
    max_finding_chars_in_synthesis: int = Field(default=3500, ge=500, le=12000)
    max_baseline_chars_in_context: int = Field(default=6000, ge=500, le=12000)
    max_takeaways_count: int = Field(default=5, ge=1, le=12)


class StyleRulesConfig(BaseModel):
    """Editierbare Redaktions-, Kürze- und Format-Override-Regeln."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    global_style_rules: str = Field(min_length=10, max_length=6000)
    format_override_rules: str = Field(min_length=10, max_length=6000)
    compact_list_keywords: list[str] = Field(default_factory=list, max_length=50)
    include_sources_section: bool = True
    sources_heading_de: str = Field(default="## Quellen", min_length=2, max_length=120)
    sources_heading_en: str = Field(default="## Sources", min_length=2, max_length=120)
    partial_notice_de: str = Field(min_length=10, max_length=500)
    partial_notice_en: str = Field(min_length=10, max_length=500)


class ReportFormatPreset(BaseModel):
    """Konfigurierbares Berichtsformat-Profil (z. B. Compact, Bullet-Liste, Tabelle, Dossier)."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    label: str = Field(min_length=2, max_length=120)
    instructions: str = Field(min_length=10, max_length=4000)
    max_subtopics_cap: int = Field(default=0, ge=0, le=20)
    omit_wrapper_sections: bool = False


class DepthProfileConfig(BaseModel):
    """Editierbares Profil eines Recherche-Modus (`fast`, `standard`, `deep`)."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    label: str = Field(min_length=2, max_length=120)
    subtopic_count: int = Field(ge=1, le=20)
    target_word_range: str = Field(min_length=2, max_length=80)
    max_subtopic_bullets: int = Field(default=8, ge=1, le=15)
    parallel_subtopics: int = Field(default=3, ge=1, le=6)
    max_enrichment_queries: int = Field(default=5, ge=0, le=10)
    enable_deep_baseline: bool = False
    deep_detail_mode: bool = False

    def to_depth_profile(self, depth: ResearchDepth) -> DepthProfile:
        """Konvertiert die Konfiguration in das Laufzeit-`DepthProfile`."""
        return DepthProfile(
            depth=depth,
            label=self.label,
            subtopic_count=self.subtopic_count,
            target_word_range=self.target_word_range,
            max_subtopic_bullets=self.max_subtopic_bullets,
            parallel_subtopics=self.parallel_subtopics,
            max_enrichment_queries=self.max_enrichment_queries,
            enable_deep_baseline=self.enable_deep_baseline,
            deep_detail_mode=self.deep_detail_mode,
        )


class PromptTemplatesConfig(BaseModel):
    """Vollständig editierbare System- und User-Prompts aller Pipeline-Phasen."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    planner_system_prompt: str = Field(min_length=10, max_length=8000)
    planner_user_prompt: str = Field(min_length=10, max_length=8000)
    deep_baseline_system_prompt: str = Field(min_length=10, max_length=4000)
    deep_baseline_prompt: str = Field(min_length=10, max_length=8000)
    investigator_system_prompt: str = Field(min_length=10, max_length=8000)
    investigator_user_prompt: str = Field(min_length=10, max_length=8000)
    investigator_deep_system_prompt: str = Field(min_length=10, max_length=8000)
    investigator_deep_user_prompt: str = Field(min_length=10, max_length=8000)
    gap_audit_system_prompt: str = Field(min_length=10, max_length=4000)
    gap_audit_user_prompt: str = Field(min_length=10, max_length=8000)
    enrichment_system_prompt: str = Field(min_length=10, max_length=4000)
    enrichment_user_prompt: str = Field(min_length=10, max_length=8000)
    synthesizer_system_prompt: str = Field(min_length=10, max_length=8000)
    synthesizer_user_prompt: str = Field(min_length=10, max_length=10000)


class FallbackSubtopicTemplate(BaseModel):
    """Notfall-Teilthemen-Vorlage bei nicht verfügbarem Planungs-Call."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    title: str = Field(min_length=2, max_length=150)
    guiding_question: str = Field(min_length=5, max_length=300)
    search_queries: list[str] = Field(min_length=1, max_length=6)


class FallbackTemplatesConfig(BaseModel):
    """Sprachspezifische Notfall-Vorlagen für den Recherche-Plan."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    de: list[FallbackSubtopicTemplate] = Field(min_length=1, max_length=10)
    en: list[FallbackSubtopicTemplate] = Field(min_length=1, max_length=10)


class DomainConfig(BaseModel):
    """Zentrales, in der Web-App sicht- und editierbares Fachlogik-Objekt."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    default_language: str = Field(default="de", pattern=r"^(de|en)$")
    default_depth: ResearchDepth = Field(default=ResearchDepth.STANDARD)
    default_report_format: str = Field(default="compact", min_length=1, max_length=40)
    max_concurrent_local_jobs: int = Field(default=4, ge=1, le=16)
    stale_job_timeout_minutes: int = Field(default=5, ge=1, le=180)

    limits: ProcessingLimitsConfig
    style: StyleRulesConfig
    report_formats: dict[str, ReportFormatPreset] = Field(min_length=1)
    depth_profiles: dict[ResearchDepth, DepthProfileConfig]
    prompts: PromptTemplatesConfig
    fallback_plan_templates: FallbackTemplatesConfig

    def get_depth_profile(self, depth: ResearchDepth) -> DepthProfile:
        """Liefert das aktive `DepthProfile` für den angeforderten Modus."""
        cfg = self.depth_profiles.get(depth) or next(iter(self.depth_profiles.values()))
        return cfg.to_depth_profile(depth)

    def to_depth_profiles_map(self) -> dict[ResearchDepth, DepthProfile]:
        """Erstellt das vollständige `ResearchDepth -> DepthProfile`-Mapping."""
        return {depth: self.get_depth_profile(depth) for depth in ResearchDepth if depth in self.depth_profiles}

    def is_compact_list_triggered(self, topic: str, focus_instructions: str, format_key: str) -> bool:
        """Prüft, ob durch Auswahl oder Schlüsselwörter im Text eine knappe Liste verlangt wird."""
        if format_key == "list":
            return True
        combined = f"{topic}\n{focus_instructions}".lower()
        return any(kw.strip().lower() in combined for kw in self.style.compact_list_keywords if kw.strip())

    def is_top_x_query(self, topic: str, focus_instructions: str = "") -> bool:
        """Erkennt, ob ein Recherche-Auftrag eine Top-X Rangliste (z. B. Top 10, Top 5) verlangt."""
        combined = f"{topic}\n{focus_instructions}".lower()
        patterns = (
            r"\btop\s*\d+\b",
            r"\b(?:die\s+)?\d+\s+best(?:en|e)?\b",
            r"\bbest(?:en|e)?\s+\d+\b",
            r"\branking\b",
            r"\bvergleichstabelle\b",
            r"\btop-?\d+\b",
        )
        return any(re.search(pat, combined, re.IGNORECASE) for pat in patterns)

    def resolve_effective_format(
        self,
        topic: str,
        focus_instructions: str,
        format_key: str,
    ) -> tuple[str, ReportFormatPreset]:
        """Ermittelt das wirksame `ReportFormatPreset` inkl. automatischer Listen-Erkennung."""
        if self.is_compact_list_triggered(topic, focus_instructions, format_key) and "list" in self.report_formats:
            return "list", self.report_formats["list"]
        if format_key in self.report_formats:
            return format_key, self.report_formats[format_key]
        fallback_key = (
            self.default_report_format
            if self.default_report_format in self.report_formats
            else next(iter(self.report_formats))
        )
        return fallback_key, self.report_formats[fallback_key]
