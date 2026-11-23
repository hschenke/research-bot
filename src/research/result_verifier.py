"""Kompakte Quellen- und Domain-Diversitätsprüfung für Recherche-Berichte."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse

from src.domain.models import SourceCitation


@dataclass(frozen=True)
class SourceVerificationSummary:
    """Metadaten über Bandbreite und Quellendiversität eines Berichts."""

    total_sources: int
    web_sources_count: int
    community_sources_count: int
    academic_sources_count: int
    distinct_domains_count: int
    verified_platforms: list[str]


def analyze_source_diversity(citations: list[SourceCitation]) -> SourceVerificationSummary:
    """Klassifiziert extrahierte Quellen nach Web, Community und Enzyklopädie/Forschung."""
    web_cnt = 0
    comm_cnt = 0
    acad_cnt = 0
    domains: set[str] = set()
    platforms: set[str] = set()

    for cite in citations:
        domain = urlparse(cite.url).netloc.lower()
        if domain.startswith("www."):
            domain = domain[4:]
        if domain:
            domains.add(domain)

        lower_title = cite.title.lower()
        lower_url = cite.url.lower()

        if "reddit.com" in lower_url or "reddit:" in lower_title:
            comm_cnt += 1
            platforms.add("Reddit")
        elif "ycombinator.com" in lower_url or "hacker news:" in lower_title:
            comm_cnt += 1
            platforms.add("Hacker News")
        elif "wikipedia.org" in lower_url or "wikipedia:" in lower_title:
            acad_cnt += 1
            platforms.add("Wikipedia")
        elif "arxiv.org" in lower_url or "arxiv:" in lower_title:
            acad_cnt += 1
            platforms.add("arXiv")
        else:
            web_cnt += 1
            platforms.add("Web")

    return SourceVerificationSummary(
        total_sources=len(citations),
        web_sources_count=web_cnt,
        community_sources_count=comm_cnt,
        academic_sources_count=acad_cnt,
        distinct_domains_count=len(domains),
        verified_platforms=sorted(platforms),
    )


def build_verification_markdown_section(
    citations: list[SourceCitation],
    language: str = "de",
) -> str:
    """Erstellt einen kompakten Quellenprüfungs-Abschnitt ab mindestens 2 Quellen."""
    if len(citations) < 2:
        return ""

    summary = analyze_source_diversity(citations)
    breakdown_parts: list[str] = []
    if summary.web_sources_count:
        breakdown_parts.append(f"{summary.web_sources_count}× Web")
    if summary.community_sources_count:
        breakdown_parts.append(f"{summary.community_sources_count}× Community")
    if summary.academic_sources_count:
        lbl = "Forschung/Wiki" if language == "de" else "Academic/Wiki"
        breakdown_parts.append(f"{summary.academic_sources_count}× {lbl}")

    if language == "de":
        return (
            "## 🛡️ Quellenprüfung\n\n"
            f"- **Abdeckung:** {summary.total_sources} Quellen aus **{summary.distinct_domains_count} unabhängigen Domains** "
            f"({', '.join(breakdown_parts)})\n"
            f"- **Plattformen:** {', '.join(summary.verified_platforms)}"
        )

    return (
        "## 🛡️ Source Verification\n\n"
        f"- **Coverage:** {summary.total_sources} sources across **{summary.distinct_domains_count} independent domains** "
        f"({', '.join(breakdown_parts)})\n"
        f"- **Platforms:** {', '.join(summary.verified_platforms)}"
    )
