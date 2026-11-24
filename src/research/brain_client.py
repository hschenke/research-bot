"""Leichtgewichtige AI-Brain-Verbindungs-, Policy-, Zitat- und Laufzeithelfer (`AI_BRAIN_KEY`)."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from typing import Any

from src.config.constants import CANCEL_POLL_SLICE_SECONDS
from src.domain.models import SourceCitation
from src.security.sanitization import sanitize_display_url

logger = logging.getLogger(__name__)

BRAIN_CALLER_NAME: str = "Research-Bot"
VALID_BRAIN_TIERS: tuple[str, ...] = ("fast", "standard", "deep")
_QUOTA_KEYWORDS: tuple[str, ...] = (
    "429",
    "too_many_requests",
    "quota",
    "resource_exhausted",
    "ratelimit",
)


def normalize_brain_tier(raw_tier: str | None) -> str:
    """Normalisiert einen Recherche-Modus auf das 1:1 passende AI-Brain-Tier (`fast`, `standard`, `deep`)."""
    cleaned = str(raw_tier or "standard").strip().lower()
    if cleaned == "quick":
        return "fast"
    if cleaned == "exhaustive":
        return "deep"
    return cleaned if cleaned in VALID_BRAIN_TIERS else "standard"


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


def resolve_brain_call_options(
    brain: Any,
    tier: str | None = None,
) -> tuple[str, bool, bool | None]:
    """Löst `(tier, allow_paid, use_maps)` direkt aus Modus (`fast`/`standard`/`deep`) + `AppBrainPolicy` auf.

    - Das Tier kommt 1:1 vom gewählten Research-Bot-Modus (`fast`, `standard`, `deep`).
    - `allow_paid` (Fail-Safe: `False`) und `maps_mode` (`resolved_use_maps`) stammen zentral aus `AppBrainPolicy`.
    """
    normalized = normalize_brain_tier(tier)
    allow_paid = False
    use_maps: bool | None = None
    try:
        policy = brain.get_app_policy()
        allow_paid = bool(getattr(policy, "allow_paid", False))
        use_maps = getattr(policy, "resolved_use_maps", None)
    except Exception as exc:
        logger.warning(
            "AppBrainPolicy konnte für Tier '%s' nicht geladen werden (%s) – erzwinge Free-Only.",
            normalized,
            exc,
        )
    return normalized, allow_paid, use_maps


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
        snippet = str(getattr(item, "snippet", "") or "").strip()[:400]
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
