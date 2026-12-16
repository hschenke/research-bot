"""Leichtgewichtige AI-Brain-Verbindungs-, Zitat- und Laufzeithelfer (`AI_BRAIN_KEY`)."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from importlib import metadata as importlib_metadata
from typing import Any

from src.config.constants import CANCEL_POLL_SLICE_SECONDS
from src.domain.models import SourceCitation
from src.security.sanitization import sanitize_display_url

logger = logging.getLogger(__name__)

BRAIN_CALLER_NAME: str = "Research-Bot"
VALID_BRAIN_TIERS: tuple[str, ...] = ("free", "paid")
_LEGACY_TIER_MAP: dict[str, str] = {
    "free": "free",
    "fast": "free",
    "quick": "free",
    "paid": "paid",
    "standard": "paid",
    "deep": "paid",
    "exhaustive": "paid",
}
_QUOTA_KEYWORDS: tuple[str, ...] = (
    "429",
    "too_many_requests",
    "quota",
    "resource_exhausted",
    "ratelimit",
)


def normalize_brain_tier(raw_tier: str | None) -> str:
    """Normalisiert einen Recherche-Modus auf das 1:1 passende AI-Brain-Tier (`free`, `paid`)."""
    cleaned = str(raw_tier or "free").strip().lower()
    return _LEGACY_TIER_MAP.get(cleaned, "free")


def get_installed_ai_brain_version() -> str:
    """Liest die im aktuellen Container installierte Version von `bot-dashboard` (`ai_brain`)."""
    try:
        return importlib_metadata.version("bot-dashboard").strip()
    except importlib_metadata.PackageNotFoundError:
        return ""
    except Exception:
        return ""


def get_supported_brain_tiers() -> frozenset[str]:
    """Liest die vom installierten `ai_brain`-Paket unterstützten `BrainTier`-Werte aus."""
    try:
        from ai_brain.models import BrainTier

        return frozenset(str(member.value).strip().lower() for member in BrainTier)
    except Exception:
        return frozenset()


def is_ai_brain_tier_compatible(
    required_tiers: Sequence[str] = VALID_BRAIN_TIERS,
    *,
    supported_tiers: frozenset[str] | None = None,
) -> bool:
    """Prüft, ob das installierte `ai_brain`-Paket alle benötigten v0.44+-Tiers (`free`, `paid`) kennt."""
    available = get_supported_brain_tiers() if supported_tiers is None else supported_tiers
    if not available:
        return True
    return all(str(tier).strip().lower() in available for tier in required_tiers)


def build_stale_ai_brain_warning(*, github_worker_active: bool) -> str | None:
    """Liefert eine klare Handlungsanweisung, wenn der Streamlit-Container noch eine alte `ai_brain`-Version lädt."""
    if is_ai_brain_tier_compatible():
        return None
    ver = get_installed_ai_brain_version()
    ver_tag = f" (v{ver})" if ver else ""
    if github_worker_active:
        return (
            f"⚠️ Veraltetes AI-Brain im App-Container{ver_tag}: Bitte in Streamlit Cloud einmal "
            "**Manage app → ⋮ → Reboot app** ausführen. Bis dahin laufen auch Free-Jobs automatisch "
            "über den GitHub-Actions-Worker."
        )
    return (
        f"⚠️ Veraltetes AI-Brain im App-Container{ver_tag}: Bitte in Streamlit Cloud einmal "
        "**Manage app → ⋮ → Reboot app** ausführen (erforderlich für v0.44+)."
    )


def resolve_runtime_brain_tier(
    raw_tier: str | None,
    *,
    supported_tiers: frozenset[str] | None = None,
) -> tuple[str, str | None]:
    """
    Liefert `(runtime_tier, warning)` passend zur installierten `ai_brain`-Version.

    Ab `bot-dashboard v0.44.0` werden `free` und `paid` direkt 1:1 verwendet.
    Falls eine veraltete Umgebung noch `<= v0.43.0` (`fast`/`standard`/`deep`) lädt,
    verhindert dieser Guard den Absturz (`'free' is not a valid BrainTier`).
    """
    canonical = normalize_brain_tier(raw_tier)
    available = get_supported_brain_tiers() if supported_tiers is None else supported_tiers
    if not available or canonical in available:
        return canonical, None

    if canonical == "free" and "fast" in available:
        mapped = "fast"
    elif canonical == "paid" and "deep" in available:
        mapped = "deep"
    elif "standard" in available:
        mapped = "standard"
    else:
        mapped = sorted(available)[0]

    warning = (
        f"Veraltete ai_brain-Version erkannt (unterstützt kein '{canonical}'-Tier) "
        f"– automatischer Kompatibilitäts-Fallback auf '{mapped}'."
    )
    return mapped, warning


def is_ai_brain_configured() -> bool:
    """Prüft schnell & ohne DB-Aufruf, ob `ai_brain` installiert und per `AI_BRAIN_KEY` konfiguriert ist."""
    try:
        import ai_brain

        return bool(ai_brain.is_configured())
    except Exception as exc:
        logger.debug("AI-Brain Verfügbarkeitsprüfung fehlgeschlagen: %s", exc)
        return False


def connect_ai_brain(caller: str = BRAIN_CALLER_NAME) -> Any:
    """Stellt eine 1-Secret Plug-&-Play-Verbindung zum zentralen AI-Brain her."""
    import ai_brain

    return ai_brain.connect(caller=caller)


def convert_brain_citations(raw_citations: Sequence[Any]) -> list[SourceCitation]:
    """Konvertiert `BrainCitation`-Einträge XSS-sicher und dedupliziert in `SourceCitation`."""
    citations: list[SourceCitation] = []
    seen_urls: set[str] = set()
    for item in raw_citations or ():
        raw_url = str(getattr(item, "url", "") or "")
        safe_url = sanitize_display_url(raw_url)
        if safe_url == "#" or safe_url in seen_urls:
            continue
        seen_urls.add(safe_url)
        title = str(getattr(item, "title", "") or "").strip()[:200]
        snippet = str(getattr(item, "snippet", "") or "").strip()[:650]
        citations.append(SourceCitation(url=safe_url, title=title, snippet=snippet))
    return citations


def is_quota_error(exc: Exception) -> bool:
    """Erkennt spezifische Quota-/Rate-Limit-Meldungen (HTTP 429 / too_many_requests)."""
    msg = str(exc).lower()
    return any(keyword in msg for keyword in _QUOTA_KEYWORDS)


def sleep_with_cancel_check(
    duration_seconds: float,
    cancel_check: Callable[[], None] | None = None,
) -> None:
    """Wartet unterbrechbar in kurzen Intervallen, damit ein Nutzer-Abbruch sofort greift."""
    deadline = time.monotonic() + max(0.0, duration_seconds)
    while True:
        if cancel_check is not None:
            cancel_check()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(CANCEL_POLL_SLICE_SECONDS, remaining))
