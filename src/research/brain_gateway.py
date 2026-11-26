"""Schlanke AI-Brain-Gateway-Schicht: 1:1 Tier-Verschmelzung (`fast`/`standard`/`deep`)."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel

from src.domain.exceptions import JobCancelledError, LLMProviderError
from src.domain.models import SourceCitation
from src.research.brain_client import (
    BRAIN_CALLER_NAME,
    connect_ai_brain,
    convert_brain_citations,
    is_ai_brain_configured,
    normalize_brain_tier,
    resolve_brain_call_options,
)

logger = logging.getLogger(__name__)
ModelT = TypeVar("ModelT", bound=BaseModel)


@dataclass(frozen=True)
class GroundedGeneration:
    """Antwort eines web-gestützten AI-Brain-Aufrufs inklusive bereinigter Quellen."""

    text: str
    citations: list[SourceCitation]


class ResearchLLMGateway(Protocol):
    """Abstrakte KI-Schnittstelle für Planung, Web-Recherche, Detail-Enrichment und Synthese."""

    def generate_structured(
        self,
        prompt: str,
        system_instruction: str,
        schema_cls: type[ModelT],
    ) -> ModelT: ...

    def generate_grounded(
        self,
        prompt: str,
        system_instruction: str,
        *,
        prefer_maps: bool = False,
    ) -> GroundedGeneration: ...


def create_research_gateway(
    *,
    brain: Any | None = None,
    tier: str = "standard",
    cancel_check: Callable[[], None] | None = None,
    on_action: Callable[[str], None] | None = None,
    language: str = "de",
) -> BrainResearchGateway:
    """Erstellt ein `BrainResearchGateway` ausschließlich über das zentrale AI-Brain (`AI_BRAIN_KEY`)."""
    if brain is None and not is_ai_brain_configured():
        raise LLMProviderError(
            "Kein gültiger AI_BRAIN_KEY konfiguriert. Bitte in .env, st.secrets oder GitHub Secrets hinterlegen."
        )
    try:
        return BrainResearchGateway(
            brain=brain,
            tier=tier,
            cancel_check=cancel_check,
            on_action=on_action,
            language=language,
        )
    except LLMProviderError:
        raise
    except Exception as exc:
        raise LLMProviderError(f"AI-Brain Verbindung fehlgeschlagen: {exc}") from exc


class BrainResearchGateway:
    """Erfüllt `ResearchLLMGateway` ausschließlich über `ai_brain` mit 1:1 Tier-Bindung."""

    def __init__(
        self,
        *,
        brain: Any | None = None,
        tier: str = "standard",
        cancel_check: Callable[[], None] | None = None,
        on_action: Callable[[str], None] | None = None,
        language: str = "de",
        owns_brain: bool | None = None,
        shared_warnings: list[str] | None = None,
        shared_lock: threading.Lock | None = None,
        cached_call_options: tuple[str, bool, bool | None] | None = None,
    ) -> None:
        self._brain = brain if brain is not None else connect_ai_brain(caller=BRAIN_CALLER_NAME)
        self._owns_brain = (brain is None) if owns_brain is None else owns_brain
        self._tier = normalize_brain_tier(tier)
        self._cancel_check = cancel_check
        self._on_action = on_action
        self._language = language
        self._warnings: list[str] = shared_warnings if shared_warnings is not None else []
        self._lock = shared_lock if shared_lock is not None else threading.Lock()
        self._cached_call_options = cached_call_options

    @property
    def brain(self) -> Any:
        return self._brain

    @property
    def tier(self) -> str:
        return self._tier

    def for_job(
        self,
        *,
        cancel_check: Callable[[], None] | None = None,
        on_action: Callable[[str], None] | None = None,
        language: str | None = None,
        tier: str | None = None,
    ) -> BrainResearchGateway:
        """Erzeugt eine leichtgewichtige Job-Sicht mit geteilter Brain-Verbindung und 1:1 Tier."""
        eff_tier = self._tier if tier is None else normalize_brain_tier(tier)
        reuse_cache = self._cached_call_options if eff_tier == self._tier else None
        return BrainResearchGateway(
            brain=self._brain,
            tier=eff_tier,
            cancel_check=cancel_check or self._cancel_check,
            on_action=on_action if on_action is not None else self._on_action,
            language=language or self._language,
            owns_brain=False,
            shared_warnings=self._warnings,
            shared_lock=self._lock,
            cached_call_options=reuse_cache,
        )

    def with_action_callback(self, on_action: Callable[[str], None]) -> BrainResearchGateway:
        """Erzeugt eine Sicht mit teilthemenspezifischer Live-Aktionsanzeige."""
        return self.for_job(on_action=on_action)

    def _emit_action(self, text: str) -> None:
        if self._on_action is not None:
            self._on_action(text)

    def _check_cancelled(self) -> None:
        if self._cancel_check is not None:
            self._cancel_check()

    def _get_call_options(self) -> tuple[str, bool, bool | None]:
        """Cached Policy-Auflösung (`allow_paid`, `maps_mode`) einmalig pro Job-Lauf."""
        with self._lock:
            if self._cached_call_options is None:
                self._cached_call_options = resolve_brain_call_options(self._brain, self._tier)
            return self._cached_call_options

    def _record_warnings(self, warnings: Sequence[str]) -> None:
        if not warnings:
            return
        with self._lock:
            for item in warnings:
                cleaned = str(item or "").strip()
                if cleaned and cleaned not in self._warnings:
                    self._warnings.append(cleaned)

    def get_warnings(self) -> list[str]:
        """Liefert alle während des Laufs gesammelten AI-Brain-Warnungen."""
        with self._lock:
            return list(self._warnings)

    def generate_text(
        self,
        prompt: str,
        system_instruction: str = "",
    ) -> GroundedGeneration:
        """Führt eine reine Textgenerierung über `brain.generate_text(...)` aus."""
        self._check_cancelled()
        eff_tier, eff_paid, _ = self._get_call_options()
        self._emit_action(f"🧠 AI-Brain Synthese ({eff_tier})...")
        try:
            res = self._brain.generate_text(
                prompt,
                tier=eff_tier,
                system_instruction=system_instruction,
                allow_paid=eff_paid,
                on_action=self._on_action,
            )
        except JobCancelledError:
            raise
        except Exception as exc:
            raise LLMProviderError(f"AI-Brain Textgenerierung fehlgeschlagen: {exc}") from exc

        self._record_warnings(getattr(res, "warnings", ()))
        return GroundedGeneration(
            text=str(getattr(res, "text", "") or ""),
            citations=convert_brain_citations(getattr(res, "citations", ())),
        )

    def generate_structured(
        self,
        prompt: str,
        system_instruction: str,
        schema_cls: type[ModelT],
    ) -> ModelT:
        """Führt eine strukturierte Schema-Abfrage über `brain.generate_structured(...)` aus."""
        self._check_cancelled()
        eff_tier, eff_paid, _ = self._get_call_options()
        self._emit_action(f"🧠 AI-Brain Strukturanalyse ({eff_tier})...")
        try:
            parsed, _model_used = self._brain.generate_structured(
                prompt,
                schema_cls,
                tier=eff_tier,
                system_instruction=system_instruction,
                allow_paid=eff_paid,
            )
            return parsed
        except JobCancelledError:
            raise
        except Exception as exc:
            raise LLMProviderError(f"AI-Brain Strukturanalyse fehlgeschlagen: {exc}") from exc

    def generate_grounded(
        self,
        prompt: str,
        system_instruction: str,
        *,
        prefer_maps: bool = False,
    ) -> GroundedGeneration:
        """Führt eine web-gestützte Anfrage via `brain.ask(...)` mit Geo-Smart Maps & Fallback aus."""
        self._check_cancelled()
        eff_tier, eff_paid, eff_maps = self._get_call_options()
        # Respektiert explizites `maps_mode="off"` (`False`) und `"always"` (`True`);
        # bei `"auto"` (`None`) aktiviert `prefer_maps=True` Google Maps für Orts-/Gastro-/Hotel-Anfragen.
        resolved_maps = True if (eff_maps is None and prefer_maps) else eff_maps

        self._emit_action(f"🧠 AI-Brain Web-Recherche ({eff_tier})...")
        ask_kwargs: dict[str, Any] = {
            "tier": eff_tier,
            "language": self._language,
            "system_instruction": system_instruction,
            "allow_paid": eff_paid,
            "on_action": self._on_action,
        }
        if resolved_maps is not None:
            ask_kwargs["use_maps"] = resolved_maps

        try:
            res = self._brain.ask(prompt, **ask_kwargs)
            text = str(getattr(res, "text", "") or "").strip()
            if text:
                self._record_warnings(getattr(res, "warnings", ()))
                return GroundedGeneration(
                    text=text,
                    citations=convert_brain_citations(getattr(res, "citations", ())),
                )
        except JobCancelledError:
            raise
        except Exception as exc:
            logger.warning("AI-Brain ask() fehlgeschlagen (%s) – nutze generate_text() Fallback.", exc)

        return self.generate_text(prompt, system_instruction=system_instruction)

    def search_web(
        self,
        query: str,
        *,
        max_results: int = 6,
        prefer_maps: bool = False,
    ) -> list[SourceCitation]:
        """Führt eine schnelle, reine Websuche (0 LLM-Calls) über `brain.search(...)` aus."""
        self._check_cancelled()
        eff_tier, eff_paid, eff_maps = self._get_call_options()
        resolved_maps = True if (eff_maps is None and prefer_maps) else eff_maps
        search_kwargs: dict[str, Any] = {
            "tier": eff_tier,
            "language": self._language,
            "max_results": max(1, min(int(max_results), 12)),
            "allow_paid": eff_paid,
            "on_action": self._on_action,
        }
        if resolved_maps is not None:
            search_kwargs["use_maps"] = resolved_maps
        try:
            res = self._brain.search(query, **search_kwargs)
        except JobCancelledError:
            raise
        except Exception as exc:
            logger.warning("AI-Brain search() für '%s' fehlgeschlagen: %s", query[:60], exc)
            return []
        return convert_brain_citations(getattr(res, "citations", ()))

    def fetch_page_text(self, url: str, *, max_chars: int = 2600) -> tuple[str, str] | None:
        """Lädt bereinigten Volltext einer Detailseite über `brain.fetch_page(...)` (SSRF-geschützt)."""
        self._check_cancelled()
        _eff_tier, eff_paid, _ = self._get_call_options()
        try:
            page = self._brain.fetch_page(url, allow_paid=eff_paid)
        except JobCancelledError:
            raise
        except Exception as exc:
            logger.debug("AI-Brain fetch_page() für '%s' übersprungen: %s", url[:60], exc)
            return None
        text = str(getattr(page, "text_content", "") or "").strip()
        if not text:
            return None
        title = str(getattr(page, "title", "") or url).strip()[:160]
        return title, text[:max_chars]

    def close(self) -> None:
        """Schließt eine selbst eröffnete AI-Brain-Verbindung sauber."""
        if self._owns_brain:
            close_fn = getattr(self._brain, "close", None)
            if callable(close_fn):
                close_fn()
