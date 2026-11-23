"""AI-Brain-Implementierung von `ResearchLLMGateway` inklusive `tier="auto"` & Job-Override."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel

from src.config.domain_loader import load_default_domain_config
from src.config.settings import AppSettings
from src.domain.domain_config import ModelRoutingConfig
from src.domain.exceptions import JobCancelledError, LLMProviderError
from src.domain.models import SourceCitation
from src.research.brain_client import (
    BRAIN_CALLER_NAME,
    connect_ai_brain,
    convert_brain_citations,
    normalize_brain_tier,
    resolve_brain_call_options,
)
from src.research.multi_source_search import search_multi_source_tools

logger = logging.getLogger(__name__)
ModelT = TypeVar("ModelT", bound=BaseModel)


@dataclass(frozen=True)
class GroundedGeneration:
    """Antwort eines KI-Aufrufs inklusive extrahierter Web-Quellen."""

    text: str
    citations: list[SourceCitation]
    model_used: str


class ResearchLLMGateway(Protocol):
    """Abstrakte KI-Schnittstelle für Planung, Web-Grounding und Synthese."""

    def generate_structured(
        self,
        prompt: str,
        system_instruction: str,
        schema_cls: type[ModelT],
        prefer_deep: bool = False,
    ) -> ModelT: ...

    def generate_grounded(
        self,
        prompt: str,
        system_instruction: str,
        use_url_context: bool = True,
        prefer_deep: bool = False,
    ) -> GroundedGeneration: ...

    def run_deep_research_agent(
        self,
        prompt: str,
        agent_name: str,
        on_poll_tick: Callable[[], None] | None = None,
        fallback_system_instruction: str = "",
    ) -> GroundedGeneration: ...


class BrainResearchGateway:
    """Erfüllt `ResearchLLMGateway` über das zentrale `ai_brain`-Framework (0 %-Default, Policy-Sync)."""

    def __init__(
        self,
        settings: AppSettings | None = None,
        *,
        brain: Any | None = None,
        tier_override: str | None = None,
        cancel_check: Callable[[], None] | None = None,
        on_action: Callable[[str], None] | None = None,
        language: str = "de",
        enable_google_search: bool = True,
        model_routing: ModelRoutingConfig | None = None,
        owns_brain: bool | None = None,
        shared_warnings: list[str] | None = None,
        shared_lock: threading.Lock | None = None,
    ) -> None:
        self._settings = settings
        self._brain = brain if brain is not None else connect_ai_brain(caller=BRAIN_CALLER_NAME)
        self._owns_brain = (brain is None) if owns_brain is None else owns_brain
        self._tier_override = normalize_brain_tier(tier_override)
        self._cancel_check = cancel_check
        self._on_action = on_action
        self._language = language
        self._enable_google_search = enable_google_search
        self._model_routing = model_routing
        self._warnings: list[str] = shared_warnings if shared_warnings is not None else []
        self._lock = shared_lock if shared_lock is not None else threading.Lock()
        self._last_model_used: str = ""

    @property
    def brain(self) -> Any:
        return self._brain

    @property
    def tier_override(self) -> str:
        return self._tier_override

    @property
    def last_model_used(self) -> str:
        return self._last_model_used

    def with_preferred_model(
        self,
        model: str = "",
        cancel_check: Callable[[], None] | None = None,
        on_action: Callable[[str], None] | None = None,
        fast_mode: bool | None = None,
        deadline_monotonic: float | None = None,
        language: str | None = None,
        available_models: list[str] | tuple[str, ...] | None = None,
        enable_google_search: bool | None = None,
        model_routing: ModelRoutingConfig | None = None,
        tier_override: str | None = None,
    ) -> BrainResearchGateway:
        """Erzeugt eine leichtgewichtige Sicht mit geteilter Brain-Verbindung und Job-Override."""
        _ = (model, fast_mode, deadline_monotonic, available_models)
        eff_override = self._tier_override if tier_override is None else tier_override
        return BrainResearchGateway(
            settings=self._settings,
            brain=self._brain,
            tier_override=eff_override,
            cancel_check=cancel_check or self._cancel_check,
            on_action=on_action if on_action is not None else self._on_action,
            language=language or self._language,
            enable_google_search=(
                self._enable_google_search if enable_google_search is None else enable_google_search
            ),
            model_routing=self._model_routing if model_routing is None else model_routing,
            owns_brain=False,
            shared_warnings=self._warnings,
            shared_lock=self._lock,
        )

    def with_action_callback(self, on_action: Callable[[str], None]) -> BrainResearchGateway:
        """Erzeugt eine Sicht mit teilthemenspezifischer Live-Aktionsanzeige."""
        return self.with_preferred_model(on_action=on_action)

    def _emit_action(self, text: str) -> None:
        if self._on_action is not None:
            self._on_action(text)

    def _check_cancelled(self) -> None:
        if self._cancel_check is not None:
            self._cancel_check()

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
        prefer_deep: bool = False,
    ) -> GroundedGeneration:
        """Führt eine reine Textgenerierung über `brain.generate_text(...)` aus."""
        _ = prefer_deep
        self._check_cancelled()
        eff_tier, eff_paid, _ = resolve_brain_call_options(self._brain, self._tier_override)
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
        model_used = str(getattr(res, "model_used", "") or "ai-brain")
        self._last_model_used = model_used
        return GroundedGeneration(
            text=str(getattr(res, "text", "") or ""),
            citations=convert_brain_citations(getattr(res, "citations", ())),
            model_used=model_used,
        )

    def generate_structured(
        self,
        prompt: str,
        system_instruction: str,
        schema_cls: type[ModelT],
        prefer_deep: bool = False,
    ) -> ModelT:
        """Führt eine strukturierte Schema-Abfrage über `brain.generate_structured(...)` aus."""
        _ = prefer_deep
        self._check_cancelled()
        eff_tier, eff_paid, _ = resolve_brain_call_options(self._brain, self._tier_override)
        self._emit_action(f"🧠 AI-Brain Strukturanalyse ({eff_tier})...")
        try:
            parsed, model_used = self._brain.generate_structured(
                prompt,
                schema_cls,
                tier=eff_tier,
                system_instruction=system_instruction,
                allow_paid=eff_paid,
            )
        except JobCancelledError:
            raise
        except Exception as exc:
            raise LLMProviderError(f"AI-Brain Strukturanalyse fehlgeschlagen: {exc}") from exc

        self._last_model_used = str(model_used or "ai-brain")
        return parsed

    def generate_grounded(
        self,
        prompt: str,
        system_instruction: str,
        use_url_context: bool = True,
        prefer_deep: bool = False,
    ) -> GroundedGeneration:
        """Führt eine web-gestützte Anfrage über `brain.ask(...)` mit `generate_text`-Fallback aus."""
        _ = use_url_context
        self._check_cancelled()
        if not self._enable_google_search:
            return self.generate_text(prompt, system_instruction=system_instruction, prefer_deep=prefer_deep)

        eff_tier, eff_paid, eff_maps = resolve_brain_call_options(self._brain, self._tier_override)
        self._emit_action(f"🧠 AI-Brain Web-Recherche ({eff_tier})...")
        ask_kwargs: dict[str, Any] = {
            "tier": eff_tier,
            "language": self._language,
            "system_instruction": system_instruction,
            "allow_paid": eff_paid,
            "on_action": self._on_action,
        }
        if eff_maps is not None:
            ask_kwargs["use_maps"] = eff_maps

        try:
            res = self._brain.ask(prompt, **ask_kwargs)
            text = str(getattr(res, "text", "") or "").strip()
            if text:
                self._record_warnings(getattr(res, "warnings", ()))
                model_used = str(getattr(res, "model_used", "") or "ai-brain")
                self._last_model_used = model_used
                return GroundedGeneration(
                    text=text,
                    citations=convert_brain_citations(getattr(res, "citations", ())),
                    model_used=model_used,
                )
        except JobCancelledError:
            raise
        except Exception as exc:
            logger.warning("AI-Brain ask() fehlgeschlagen (%s) – versuche generate_text() Fallback.", exc)

        return self.generate_text(prompt, system_instruction=system_instruction, prefer_deep=prefer_deep)

    def run_deep_research_agent(
        self,
        prompt: str,
        agent_name: str,
        on_poll_tick: Callable[[], None] | None = None,
        fallback_system_instruction: str = "",
    ) -> GroundedGeneration:
        """Führt eine vertiefte Voranalyse über `brain.ask(...)` gemäß Policy/Override aus."""
        _ = agent_name
        self._check_cancelled()
        self._emit_action(f"🔬 AI-Brain Deep-Analyse ({self._tier_override})...")
        sys_inst = (
            fallback_system_instruction.strip()
            or load_default_domain_config().prompts.deep_baseline_fallback_system_prompt
        )
        result = self.generate_grounded(
            prompt=prompt,
            system_instruction=sys_inst,
            use_url_context=False,
            prefer_deep=True,
        )
        if on_poll_tick is not None:
            on_poll_tick()
        return result

    def search_external_sources(self, query: str) -> list[SourceCitation]:
        """Durchsucht Quellen primär über `brain.search(...)` mit lokalem Multi-Source-Fallback."""
        if not query.strip():
            return []
        self._check_cancelled()
        self._emit_action(f"🧭 AI-Brain Zusatzquellen zu »{query[:48]}«...")
        try:
            return search_multi_source_tools(
                query,
                language=self._language,
                routing=self._model_routing,
                settings=self._settings,
                brain=self._brain,
                tier_override=self._tier_override,
                on_action=self._on_action,
            )
        except JobCancelledError:
            raise
        except Exception as exc:
            logger.debug("AI-Brain Zusatzquellen-Suche für '%s' fehlgeschlagen: %s", query, exc)
            return []

    def close(self) -> None:
        """Schließt eine selbst eröffnete AI-Brain-Verbindung sauber."""
        if self._owns_brain:
            close_fn = getattr(self._brain, "close", None)
            if callable(close_fn):
                close_fn()
