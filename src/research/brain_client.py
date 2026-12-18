"""Leichtgewichtige AI-Brain-Verbindungs-, Zitat- und Laufzeithelfer (`AI_BRAIN_KEY`)."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, MutableMapping, Sequence
from dataclasses import dataclass
from importlib import metadata as importlib_metadata
from typing import Any

from src.__version__ import __version__
from src.config.constants import CANCEL_POLL_SLICE_SECONDS
from src.domain.models import SourceCitation
from src.security.sanitization import sanitize_display_url

logger = logging.getLogger(__name__)

BRAIN_CALLER_NAME: str = "Research-Bot"
VERSION_STATUS_CACHE_TTL_SECONDS: float = 300.0
AI_BRAIN_VERSION_CACHE_KEY: str = "_cached_ai_brain_version_display"
AI_BRAIN_VERSION_CACHE_TS_KEY: str = "_cached_ai_brain_version_checked_at"
AI_BRAIN_VERSION_CACHE_APP_VER_KEY: str = "_cached_ai_brain_version_app_ver"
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
_PROFILE_REGISTER_LOCK = threading.Lock()
_PROFILE_REGISTERED: bool = False


@dataclass(frozen=True)
class AiBrainVersionDisplay:
    """Normalized live AI-Brain version status for sidebar display."""

    caption: str = ""
    warning: str | None = None
    installed_version: str = ""
    latest_version: str = ""
    status: str = "Unknown"


def build_research_bot_profile() -> Any | None:
    """Builds the declarative Research-Bot app profile if `ai_brain >= 0.45.0` is installed."""
    try:
        from ai_brain import (
            AppProfileSpec,
            ExecutionMode,
            ModelPreference,
            PaidSearchMode,
            ScrapeMode,
            SearchPolicySpec,
            build_task_preset,
        )
    except ImportError:
        return None

    supports_paid_search_overrides = "paid_max_search_tools" in getattr(SearchPolicySpec, "model_fields", {})
    search_policy: dict[str, Any] = {
        "max_search_tools": 3,
        "early_stop_min_hits": 4,
        "allow_trailing_tools": False,
        "paid_search": PaidSearchMode.ON,
    }
    investigate_policy: dict[str, Any] = {
        "max_search_tools": 3,
        "early_stop_min_hits": 4,
        "scrape_mode": ScrapeMode.ON_DEMAND,
        "max_pages_to_scrape": 1,
        "paid_search": PaidSearchMode.ON,
    }
    if supports_paid_search_overrides:
        search_policy.update({"paid_max_search_tools": 4, "paid_early_stop_min_hits": 0})
        investigate_policy.update(
            {
                "paid_max_search_tools": 4,
                "paid_early_stop_min_hits": 0,
                "paid_scrape_mode": ScrapeMode.ALWAYS,
                "paid_max_pages_to_scrape": 3,
            }
        )

    return AppProfileSpec(
        app_id="research-bot",
        display_name="Research-Bot",
        icon="🔬",
        description=(
            "Autonomous web research bot with planning, grounded investigation, "
            "fact enrichment, and report synthesis."
        ),
        app_version=__version__,
        tasks=[
            build_task_preset(
                "structured_fast",
                task_id="plan",
                label="Plan & Audit",
                description="Topic decomposition, gap audit, and benchmark evaluation.",
                model_preference=ModelPreference.BALANCED,
                thinking_level="low",
                paid_thinking_level="medium",
                paid_execution_mode=ExecutionMode.SINGLE,
            ),
            build_task_preset(
                "web_search",
                task_id="search",
                label="Web Search",
                description="Fast entity web search without LLM calls during fact enrichment.",
                search=search_policy,
            ),
            build_task_preset(
                "grounded_ask",
                task_id="investigate",
                label="Investigate",
                description="Web-grounded subtopic investigation and baseline analysis.",
                model_preference=ModelPreference.BALANCED,
                thinking_level="medium",
                paid_thinking_level="high",
                paid_execution_mode=ExecutionMode.SINGLE,
                search=investigate_policy,
            ),
            build_task_preset(
                "structured_quality",
                task_id="synthesize",
                label="Synthesize",
                description="Final structured report synthesis with dual-merge quality in Paid mode.",
                paid_execution_mode=ExecutionMode.DUAL_MERGE,
                paid_thinking_level="high",
            ),
        ],
    )


RESEARCH_BOT_PROFILE: Any | None = build_research_bot_profile()


def reset_profile_registration_cache() -> None:
    """Resets the process-wide profile registration flag (intended for unit tests)."""
    global _PROFILE_REGISTERED
    with _PROFILE_REGISTER_LOCK:
        _PROFILE_REGISTERED = False


def register_research_bot_profile(brain: Any, *, force: bool = False) -> bool:
    """Registers `RESEARCH_BOT_PROFILE` once per process on compatible `ai_brain` instances."""
    global _PROFILE_REGISTERED
    if brain is None or not hasattr(brain, "register_app_profile") or RESEARCH_BOT_PROFILE is None:
        return False
    with _PROFILE_REGISTER_LOCK:
        if _PROFILE_REGISTERED and not force:
            return False
        try:
            brain.register_app_profile(RESEARCH_BOT_PROFILE)
        except Exception as exc:
            logger.warning("AI-Brain app profile registration skipped: %s", exc)
            return False
        _PROFILE_REGISTERED = True
        return True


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


def connect_ai_brain(caller: str = BRAIN_CALLER_NAME, *, register_profile: bool = True) -> Any:
    """Stellt eine 1-Secret Plug-&-Play-Verbindung zum zentralen AI-Brain her."""
    import ai_brain

    brain = ai_brain.connect(caller=caller)
    if register_profile:
        register_research_bot_profile(brain)
    return brain


def _build_fallback_version_display(installed_version: str) -> AiBrainVersionDisplay:
    """Builds a minimal version display when live check or `ai_brain >= 0.45.0` is unavailable."""
    if not installed_version:
        return AiBrainVersionDisplay()
    return AiBrainVersionDisplay(
        caption=f"AI-Brain `v{installed_version}`",
        installed_version=installed_version,
    )


def fetch_ai_brain_version_display() -> AiBrainVersionDisplay:
    """Fetches live AI-Brain version status with graceful fallback for offline/legacy environments."""
    installed = get_installed_ai_brain_version()
    if not is_ai_brain_configured():
        return _build_fallback_version_display(installed)
    try:
        from ai_brain import build_stale_version_warning, format_version_caption
    except ImportError:
        return _build_fallback_version_display(installed)

    brain: Any | None = None
    try:
        brain = connect_ai_brain(caller=BRAIN_CALLER_NAME)
        if not hasattr(brain, "get_version_status"):
            return _build_fallback_version_display(installed)
        status = brain.get_version_status()
        return AiBrainVersionDisplay(
            caption=format_version_caption(status),
            warning=build_stale_version_warning(status),
            installed_version=str(getattr(status, "installed_version", "") or installed),
            latest_version=str(getattr(status, "latest_version", "") or ""),
            status=str(getattr(status, "status", "Unknown") or "Unknown"),
        )
    except Exception as exc:
        logger.debug("AI-Brain live version check skipped: %s", exc)
        return _build_fallback_version_display(installed)
    finally:
        close_fn = getattr(brain, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception as exc:
                logger.debug("AI-Brain connection close failed after version check: %s", exc)


def get_cached_ai_brain_version_display(
    session_state: MutableMapping[str, Any],
    *,
    ttl_seconds: float = VERSION_STATUS_CACHE_TTL_SECONDS,
    now_monotonic: float | None = None,
) -> AiBrainVersionDisplay:
    """Caches `AiBrainVersionDisplay` in `session_state` for `ttl_seconds` (~300s)."""
    now = time.monotonic() if now_monotonic is None else float(now_monotonic)
    cached = session_state.get(AI_BRAIN_VERSION_CACHE_KEY)
    checked_at = session_state.get(AI_BRAIN_VERSION_CACHE_TS_KEY)
    cached_ver = session_state.get(AI_BRAIN_VERSION_CACHE_APP_VER_KEY)
    if (
        isinstance(cached, AiBrainVersionDisplay)
        and isinstance(checked_at, (int, float))
        and cached_ver == __version__
        and (now - float(checked_at)) < ttl_seconds
    ):
        return cached

    fresh = fetch_ai_brain_version_display()
    session_state[AI_BRAIN_VERSION_CACHE_KEY] = fresh
    session_state[AI_BRAIN_VERSION_CACHE_TS_KEY] = now
    session_state[AI_BRAIN_VERSION_CACHE_APP_VER_KEY] = __version__
    return fresh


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
