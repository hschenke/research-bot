"""Schlanke AI-Brain-Gateway-Schicht: 1:1 Tier-Verschmelzung (`free`/`paid`) über das zentrale AI-Brain."""

from __future__ import annotations

import inspect
import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel

from src.domain.exceptions import JobCancelledError, LLMProviderError
from src.domain.models import SourceCitation, UsageTelemetry
from src.research.brain_client import (
    BRAIN_CALLER_NAME,
    connect_ai_brain,
    convert_brain_citations,
    is_ai_brain_configured,
    normalize_brain_tier,
    register_research_bot_profile,
    resolve_runtime_brain_tier,
)

logger = logging.getLogger(__name__)
ModelT = TypeVar("ModelT", bound=BaseModel)


def _supports_kwarg(fn: Any, kwarg_name: str) -> bool:
    """Prüft sicher, ob eine Methode ein optionales Keyword-Argument akzeptiert (z. B. `cancel_check`)."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            return True
        if param.name == kwarg_name and param.kind in (
            inspect.Parameter.KEYWORD_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            return True
    return False


def filter_supported_kwargs(fn: Any, optional_kwargs: dict[str, Any]) -> dict[str, Any]:
    """Filters optional keyword args to those accepted by `fn` for legacy/test-double compatibility."""
    return {
        key: value
        for key, value in optional_kwargs.items()
        if value is not None and _supports_kwarg(fn, key)
    }


@dataclass
class _UsageAccumulator:
    """Thread-sicher über `_lock` verwalteter Laufzeit-Zähler für Token- & Kosten-Telemetrie."""

    estimated_cost_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    thought_tokens: int = 0
    llm_calls: int = 0

    def add_result(self, result: Any) -> None:
        self.llm_calls += 1
        if result is None:
            return
        try:
            cost = float(getattr(result, "estimated_cost_usd", 0.0) or 0.0)
            if cost > 0.0:
                self.estimated_cost_usd += cost
        except (TypeError, ValueError):
            pass
        for attr in ("input_tokens", "output_tokens", "thought_tokens"):
            try:
                val = int(getattr(result, attr, 0) or 0)
                if val > 0:
                    setattr(self, attr, getattr(self, attr) + val)
            except (TypeError, ValueError):
                pass

    def snapshot(self) -> UsageTelemetry:
        return UsageTelemetry(
            estimated_cost_usd=round(self.estimated_cost_usd, 6),
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            thought_tokens=self.thought_tokens,
            llm_calls=self.llm_calls,
        )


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
        *,
        task: str | None = None,
        source_scope: str | None = None,
    ) -> ModelT: ...

    def generate_grounded(
        self,
        prompt: str,
        system_instruction: str,
        *,
        prefer_maps: bool = False,
        task: str | None = None,
        source_scope: str | None = None,
    ) -> GroundedGeneration: ...


def create_research_gateway(
    *,
    brain: Any | None = None,
    tier: str = "free",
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
    """Erfüllt `ResearchLLMGateway` über `ai_brain` mit 1:1 Tier-Bindung, Hybrid-Fusion & Auto-Maps."""

    def __init__(
        self,
        *,
        brain: Any | None = None,
        tier: str = "free",
        cancel_check: Callable[[], None] | None = None,
        on_action: Callable[[str], None] | None = None,
        language: str = "de",
        owns_brain: bool | None = None,
        shared_warnings: list[str] | None = None,
        shared_usage: _UsageAccumulator | None = None,
        shared_lock: threading.Lock | None = None,
    ) -> None:
        self._brain = brain if brain is not None else connect_ai_brain(caller=BRAIN_CALLER_NAME)
        register_research_bot_profile(self._brain)
        self._owns_brain = (brain is None) if owns_brain is None else owns_brain
        self._tier = normalize_brain_tier(tier)
        self._runtime_tier, tier_compat_warning = resolve_runtime_brain_tier(self._tier)
        self._cancel_check = cancel_check
        self._on_action = on_action
        self._language = language
        self._warnings: list[str] = shared_warnings if shared_warnings is not None else []
        self._usage: _UsageAccumulator = shared_usage if shared_usage is not None else _UsageAccumulator()
        self._lock = shared_lock if shared_lock is not None else threading.Lock()
        if tier_compat_warning:
            logger.warning("%s", tier_compat_warning)
            self._record_warnings((tier_compat_warning,))

    def _apply_tier_kwargs(self, fn: Any, kwargs: dict[str, Any]) -> None:
        """Setzt das laufzeitkompatible AI-Brain-Tier und erzwingt bei Legacy-Free striktes `free_only`."""
        kwargs["tier"] = self._runtime_tier
        if self._tier == "free" and self._runtime_tier != "free" and _supports_kwarg(fn, "free_only"):
            kwargs["free_only"] = True

    @staticmethod
    def _apply_profile_kwargs(
        fn: Any,
        kwargs: dict[str, Any],
        *,
        task: str | None = None,
        source_scope: str | None = None,
    ) -> None:
        """Passes optional `task` and `source_scope` only when supported by the target `ai_brain` method."""
        if task is not None and _supports_kwarg(fn, "task"):
            kwargs["task"] = task
        if source_scope is not None and _supports_kwarg(fn, "source_scope"):
            kwargs["source_scope"] = source_scope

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
        isolate_telemetry: bool = True,
    ) -> BrainResearchGateway:
        """Erzeugt eine leichtgewichtige Job-Sicht mit geteilter Brain-Verbindung und 1:1 Tier."""
        eff_tier = self._tier if tier is None else normalize_brain_tier(tier)
        return BrainResearchGateway(
            brain=self._brain,
            tier=eff_tier,
            cancel_check=cancel_check or self._cancel_check,
            on_action=on_action if on_action is not None else self._on_action,
            language=language or self._language,
            owns_brain=False,
            shared_warnings=None if isolate_telemetry else self._warnings,
            shared_usage=None if isolate_telemetry else self._usage,
            shared_lock=None if isolate_telemetry else self._lock,
        )

    def with_action_callback(self, on_action: Callable[[str], None]) -> BrainResearchGateway:
        """Erzeugt eine Sicht mit teilthemenspezifischer Live-Aktionsanzeige im selben Job-Scope."""
        return self.for_job(on_action=on_action, isolate_telemetry=False)

    def _emit_action(self, text: str) -> None:
        if self._on_action is not None:
            self._on_action(text)

    def _guarded_on_action(self, text: str) -> None:
        """Prüft vor jeder AI-Brain-Teilstufe auf Abbruch und leitet Status-Updates weiter."""
        self._check_cancelled()
        self._emit_action(text)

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

    def _record_usage(self, result: Any) -> None:
        with self._lock:
            self._usage.add_result(result)

    def get_usage_summary(self) -> UsageTelemetry:
        """Liefert die bisher akkumulierte AI-Brain Token- und Kosten-Telemetrie dieses Jobs."""
        with self._lock:
            return self._usage.snapshot()

    def get_warnings(self) -> list[str]:
        """Liefert alle während des Laufs gesammelten AI-Brain-Warnungen."""
        with self._lock:
            return list(self._warnings)

    def generate_text(
        self,
        prompt: str,
        system_instruction: str = "",
        *,
        task: str | None = None,
        source_scope: str | None = None,
    ) -> GroundedGeneration:
        """Führt eine reine Textgenerierung über `brain.generate_text(...)` aus."""
        self._check_cancelled()
        self._emit_action(f"🧠 AI-Brain Synthese ({self._tier})...")
        kwargs: dict[str, Any] = {
            "system_instruction": system_instruction,
            "on_action": self._guarded_on_action,
        }
        self._apply_tier_kwargs(self._brain.generate_text, kwargs)
        self._apply_profile_kwargs(
            self._brain.generate_text,
            kwargs,
            task=task,
            source_scope=source_scope,
        )
        if _supports_kwarg(self._brain.generate_text, "cancel_check"):
            kwargs["cancel_check"] = self._check_cancelled
        try:
            res = self._brain.generate_text(prompt, **kwargs)
        except JobCancelledError:
            raise
        except Exception as exc:
            self._check_cancelled()
            raise LLMProviderError(f"AI-Brain Textgenerierung fehlgeschlagen: {exc}") from exc

        self._check_cancelled()
        self._record_warnings(getattr(res, "warnings", ()))
        self._record_usage(res)
        return GroundedGeneration(
            text=str(getattr(res, "text", "") or ""),
            citations=convert_brain_citations(getattr(res, "citations", ())),
        )

    def generate_structured(
        self,
        prompt: str,
        system_instruction: str,
        schema_cls: type[ModelT],
        *,
        task: str | None = None,
        source_scope: str | None = None,
    ) -> ModelT:
        """Führt eine strukturierte Schema-Abfrage aus und erfasst Token- & Kosten-Telemetrie."""
        self._check_cancelled()
        self._emit_action(f"🧠 AI-Brain Strukturanalyse ({self._tier})...")
        detailed_fn = getattr(self._brain, "generate_structured_with_details", None)
        target_fn = detailed_fn if callable(detailed_fn) else self._brain.generate_structured
        kwargs: dict[str, Any] = {
            "system_instruction": system_instruction,
        }
        self._apply_tier_kwargs(target_fn, kwargs)
        self._apply_profile_kwargs(target_fn, kwargs, task=task, source_scope=source_scope)
        if _supports_kwarg(target_fn, "on_action"):
            kwargs["on_action"] = self._guarded_on_action
        if _supports_kwarg(target_fn, "cancel_check"):
            kwargs["cancel_check"] = self._check_cancelled
        try:
            if callable(detailed_fn):
                res = detailed_fn(prompt, schema_cls, **kwargs)
                self._check_cancelled()
                self._record_warnings(getattr(res, "warnings", ()))
                self._record_usage(res)
                return res.parsed
            parsed, _model_used = self._brain.generate_structured(
                prompt,
                schema_cls,
                **kwargs,
            )
            self._check_cancelled()
            self._record_usage(None)
            return parsed
        except JobCancelledError:
            raise
        except Exception as exc:
            self._check_cancelled()
            raise LLMProviderError(f"AI-Brain Strukturanalyse fehlgeschlagen: {exc}") from exc

    def generate_grounded(
        self,
        prompt: str,
        system_instruction: str,
        *,
        prefer_maps: bool = False,
        task: str | None = None,
        source_scope: str | None = None,
    ) -> GroundedGeneration:
        """Führt eine web-gestützte Anfrage via `brain.ask(...)` mit permanentem Auto-Maps-Grounding aus."""
        self._check_cancelled()
        self._emit_action(f"🧠 AI-Brain Web-Recherche ({self._tier})...")
        ask_kwargs: dict[str, Any] = {
            "language": self._language,
            "system_instruction": system_instruction,
            "on_action": self._guarded_on_action,
        }
        self._apply_tier_kwargs(self._brain.ask, ask_kwargs)
        self._apply_profile_kwargs(
            self._brain.ask,
            ask_kwargs,
            task=task,
            source_scope=source_scope,
        )
        if _supports_kwarg(self._brain.ask, "cancel_check"):
            ask_kwargs["cancel_check"] = self._check_cancelled
        # Maps Grounding läuft immer im Auto-Modus (Geo-Smart):
        # Lokaler Orts-/Gastro-/Hotelbezug aktiviert `use_maps=True`, sonst Auto-Erkennung im AI-Brain (`None`).
        if prefer_maps:
            ask_kwargs["use_maps"] = True

        try:
            res = self._brain.ask(prompt, **ask_kwargs)
            self._check_cancelled()
            self._record_usage(res)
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
            self._check_cancelled()
            logger.warning("AI-Brain ask() fehlgeschlagen (%s) – nutze generate_text() Fallback.", exc)

        self._check_cancelled()
        return self.generate_text(
            prompt,
            system_instruction=system_instruction,
            task=task,
            source_scope=source_scope,
        )

    def search_web(
        self,
        query: str,
        *,
        max_results: int = 6,
        prefer_maps: bool = False,
        task: str | None = None,
        source_scope: str | None = None,
    ) -> list[SourceCitation]:
        """Führt eine schnelle, reine Websuche (0 LLM-Calls) über `brain.search(...)` im Auto-Maps-Modus aus."""
        self._check_cancelled()
        search_kwargs: dict[str, Any] = {
            "language": self._language,
            "max_results": max(1, min(int(max_results), 12)),
            "on_action": self._guarded_on_action,
        }
        self._apply_tier_kwargs(self._brain.search, search_kwargs)
        self._apply_profile_kwargs(
            self._brain.search,
            search_kwargs,
            task=task,
            source_scope=source_scope,
        )
        if _supports_kwarg(self._brain.search, "cancel_check"):
            search_kwargs["cancel_check"] = self._check_cancelled
        if prefer_maps:
            search_kwargs["use_maps"] = True
        try:
            res = self._brain.search(query, **search_kwargs)
        except JobCancelledError:
            raise
        except Exception as exc:
            self._check_cancelled()
            logger.warning("AI-Brain search() für '%s' fehlgeschlagen: %s", query[:60], exc)
            return []
        self._check_cancelled()
        return convert_brain_citations(getattr(res, "citations", ()))

    def fetch_page_text(self, url: str, *, max_chars: int = 2600) -> tuple[str, str] | None:
        """Lädt bereinigten Volltext einer Detailseite über `brain.fetch_page(...)` (SSRF-geschützt)."""
        self._check_cancelled()
        fetch_kwargs: dict[str, Any] = {}
        if _supports_kwarg(self._brain.fetch_page, "cancel_check"):
            fetch_kwargs["cancel_check"] = self._check_cancelled
        try:
            page = self._brain.fetch_page(url, **fetch_kwargs)
        except JobCancelledError:
            raise
        except Exception as exc:
            self._check_cancelled()
            logger.debug("AI-Brain fetch_page() für '%s' übersprungen: %s", url[:60], exc)
            return None
        self._check_cancelled()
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
