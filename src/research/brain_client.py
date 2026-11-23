"""Leichtgewichtige AI-Brain-Verbindungs-, Policy- und Konvertierungshelfer (1-Secret `AI_BRAIN_KEY`)."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

from src.domain.models import SourceCitation
from src.security.sanitization import sanitize_display_url

logger = logging.getLogger(__name__)

BRAIN_CALLER_NAME: str = "Research-Bot"
VALID_BRAIN_TIERS: tuple[str, ...] = ("auto", "fast", "standard", "deep")


def normalize_brain_tier(raw_tier: str | None) -> str:
    """Normalisiert ein optionales Job-Tier auf `auto`, `fast`, `standard` oder `deep`."""
    cleaned = str(raw_tier or "auto").strip().lower()
    return cleaned if cleaned in VALID_BRAIN_TIERS else "auto"


def is_ai_brain_configured() -> bool:
    """Prüft schnell & ohne DB-Aufruf, ob `ai_brain` installiert und per `AI_BRAIN_KEY` konfiguriert ist."""
    try:
        import ai_brain

        return bool(ai_brain.is_configured())
    except Exception as exc:
        logger.debug("AI-Brain Verfügbarkeitsprüfung ergab Fallback: %s", exc)
        return False


def connect_ai_brain(caller: str = BRAIN_CALLER_NAME) -> Any:
    """Stellt eine 1-Secret Plug-&-Play-Verbindung zum zentralen AI-Brain her."""
    import ai_brain

    return ai_brain.connect(caller=caller)


@contextmanager
def borrow_ai_brain(
    existing_brain: Any | None = None,
    caller: str = BRAIN_CALLER_NAME,
) -> Iterator[Any]:
    """Nutzt eine vorhandene Brain-Instanz oder öffnet & schließt eine temporäre Verbindung."""
    if existing_brain is not None:
        yield existing_brain
        return

    brain = connect_ai_brain(caller=caller)
    try:
        yield brain
    finally:
        close_fn = getattr(brain, "close", None)
        if callable(close_fn):
            close_fn()


def resolve_brain_call_options(
    brain: Any,
    tier_override: str | None = None,
) -> tuple[str, bool | None, bool | None]:
    """Löst `(tier, allow_paid, use_maps)` gemäß AppBrainPolicy & optionalem Job-Override auf.

    - Bei `tier_override == "auto"` wird `("auto", None, None)` geliefert, sodass `ai_brain`
      die gespeicherte `AppBrainPolicy` (inkl. `llm_tier`, `search_tier`, `maps_mode`, `allow_paid`) anwendet.
    - Bei explizitem Override (`fast`/`standard`/`deep`) wird weiterhin `brain.get_app_policy().allow_paid`
      (Fail-Safe: `False`) und `policy.resolved_use_maps` respektiert.
    """
    normalized = normalize_brain_tier(tier_override)
    if normalized == "auto":
        return "auto", None, None

    allow_paid = False
    use_maps: bool | None = None
    try:
        policy = brain.get_app_policy()
        allow_paid = bool(getattr(policy, "allow_paid", False))
        use_maps = getattr(policy, "resolved_use_maps", None)
    except Exception as exc:
        logger.warning(
            "AppBrainPolicy konnte für Tier-Override '%s' nicht geladen werden (%s) – erzwinge Free-Only.",
            normalized,
            exc,
        )
    return normalized, allow_paid, use_maps


def convert_brain_citations(raw_citations: Sequence[Any]) -> list[SourceCitation]:
    """Konvertiert `BrainCitation`-Einträge SSRF-/XSS-sicher und dedupliziert in `SourceCitation`."""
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


def is_brain_ssrf_error(exc: BaseException) -> bool:
    """Erkennt eine `BrainSSRFError`-Blockade aus `ai_brain` sicher ohne harte Import-Abhängigkeit."""
    try:
        from ai_brain.exceptions import BrainSSRFError

        return isinstance(exc, BrainSSRFError)
    except ImportError:
        return type(exc).__name__ == "BrainSSRFError"
