"""Unter-Tab für globale AI-Brain Optionen (Fast/Standard/Deep, Maps Grounding & Free/Paid)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import streamlit as st

from src.domain.enums import AuthRole
from src.research.brain_client import (
    BRAIN_CALLER_NAME,
    connect_ai_brain,
    is_ai_brain_configured,
)

logger = logging.getLogger(__name__)

_TIER_OPTIONS: tuple[str, ...] = ("fast", "standard", "deep")
_TIER_LABELS: dict[str, str] = {
    "fast": "Fast",
    "standard": "Standard",
    "deep": "Deep",
}
_MAPS_OPTIONS: tuple[str, ...] = ("auto", "always", "off")
_MAPS_LABELS: dict[str, str] = {
    "auto": "Auto",
    "always": "Always",
    "off": "Off",
}
_WIDGET_KEYS: tuple[str, ...] = (
    "ai_brain_llm_tier",
    "ai_brain_search_tier",
    "ai_brain_maps_mode",
    "ai_brain_allow_paid",
)


@dataclass(frozen=True)
class _BrainPolicySnapshot:
    """Aufbereiteter Verbindungs- und Policy-Zustand für die UI."""

    is_online: bool
    backend_name: str
    llm_tier: str
    search_tier: str
    maps_mode: str
    allow_paid: bool
    error_detail: str = ""


def _default_policy_snapshot(*, error_detail: str = "") -> _BrainPolicySnapshot:
    """Liefert die kostenfreien Research-Bot-Defaults (`Deep`/`Standard`/`Auto`/`Free`)."""
    llm_tier, search_tier, maps_mode, allow_paid = "deep", "standard", "auto", False
    try:
        from ai_brain import default_app_policy

        default_pol = default_app_policy(BRAIN_CALLER_NAME)
        llm_tier = str(default_pol.llm_tier.value)
        search_tier = str(default_pol.search_tier.value)
        maps_mode = str(default_pol.maps_mode)
        allow_paid = bool(default_pol.allow_paid)
    except Exception as exc:
        logger.debug("Fallback-Default-Policy verwendet: %s", exc)
    return _BrainPolicySnapshot(
        is_online=False,
        backend_name="Fallback",
        llm_tier=llm_tier if llm_tier in _TIER_OPTIONS else "deep",
        search_tier=search_tier if search_tier in _TIER_OPTIONS else "standard",
        maps_mode=maps_mode if maps_mode in _MAPS_OPTIONS else "auto",
        allow_paid=allow_paid,
        error_detail=error_detail,
    )


def _load_brain_policy_snapshot() -> tuple[_BrainPolicySnapshot, Any | None]:
    """Verbindet sich bei gesetztem `AI_BRAIN_KEY` und lädt `brain.get_app_policy()`."""
    if not is_ai_brain_configured():
        return _default_policy_snapshot(), None

    brain: Any | None = None
    try:
        brain = connect_ai_brain(caller=BRAIN_CALLER_NAME)
        policy = brain.get_app_policy()
        llm_val = str(getattr(policy.llm_tier, "value", policy.llm_tier)).strip().lower()
        search_val = str(getattr(policy.search_tier, "value", policy.search_tier)).strip().lower()
        maps_val = str(getattr(policy, "maps_mode", "auto")).strip().lower()
        snapshot = _BrainPolicySnapshot(
            is_online=True,
            backend_name=str(getattr(brain, "backend_name", "Turso") or "Turso"),
            llm_tier=llm_val if llm_val in _TIER_OPTIONS else "deep",
            search_tier=search_val if search_val in _TIER_OPTIONS else "standard",
            maps_mode=maps_val if maps_val in _MAPS_OPTIONS else "auto",
            allow_paid=bool(getattr(policy, "allow_paid", False)),
        )
        return snapshot, brain
    except Exception as exc:
        logger.warning("AI-Brain Optionen nicht erreichbar (%s) – Fallback aktiv.", exc)
        if brain is not None and callable(getattr(brain, "close", None)):
            brain.close()
        return _default_policy_snapshot(error_detail=str(exc)), None


def _persist_policy(
    brain: Any,
    *,
    llm_tier: str,
    search_tier: str,
    maps_mode: str,
    allow_paid: bool,
) -> None:
    """Speichert `AppBrainPolicy` zentral in Turso (synchron für UI & GitHub Actions Worker)."""
    from ai_brain import AppBrainPolicy, BrainTier

    updated_policy = AppBrainPolicy(
        llm_tier=BrainTier(llm_tier),
        search_tier=BrainTier(search_tier),
        maps_mode=maps_mode,
        allow_paid=bool(allow_paid),
    )
    brain.set_app_policy(updated_policy)


def _clear_widget_state() -> None:
    for key in _WIDGET_KEYS:
        st.session_state.pop(key, None)


def render_ai_brain_options_tab(role: AuthRole) -> None:
    """Rendert den Unter-Tab `🧠 AI-Brain Optionen` mit Online/Fallback-Status und Policy-Formular."""
    is_admin = role == AuthRole.ADMIN
    snapshot, brain = _load_brain_policy_snapshot()
    try:
        budget_label = "Paid" if snapshot.allow_paid else "Free"
        if snapshot.is_online:
            st.caption(
                f"🟢 **Online** (`{snapshot.backend_name}`) · Budget: **{budget_label}** · Sync: UI & Worker"
            )
        else:
            st.caption("🟠 **Fallback** · Lokales Gemini-Gateway aktiv")
            if snapshot.error_detail:
                st.warning(f"AI-Brain aktuell nicht erreichbar – lokales Fallback aktiv ({snapshot.error_detail}).")
            else:
                st.info("Setze `AI_BRAIN_KEY` in `.env`, `st.secrets` oder GitHub Actions Secrets für Online-Sync.")

        can_edit = is_admin and snapshot.is_online
        with st.form("form_ai_brain_options", clear_on_submit=False):
            col_llm, col_search, col_maps = st.columns(3)
            with col_llm:
                selected_llm = st.selectbox(
                    "Standard AI-Tier",
                    options=list(_TIER_OPTIONS),
                    index=_TIER_OPTIONS.index(snapshot.llm_tier),
                    format_func=lambda t: _TIER_LABELS[t],
                    disabled=not can_edit,
                    key="ai_brain_llm_tier",
                )
            with col_search:
                selected_search = st.selectbox(
                    "Standard Websearch-Tier",
                    options=list(_TIER_OPTIONS),
                    index=_TIER_OPTIONS.index(snapshot.search_tier),
                    format_func=lambda t: _TIER_LABELS[t],
                    disabled=not can_edit,
                    key="ai_brain_search_tier",
                )
            with col_maps:
                selected_maps = st.selectbox(
                    "Maps Grounding",
                    options=list(_MAPS_OPTIONS),
                    index=_MAPS_OPTIONS.index(snapshot.maps_mode),
                    format_func=lambda m: _MAPS_LABELS[m],
                    disabled=not can_edit,
                    key="ai_brain_maps_mode",
                )

            allow_paid = st.checkbox(
                "💳 Paid-Modelle bei Bedarf erlauben (allow_paid)",
                value=snapshot.allow_paid,
                disabled=not can_edit,
                key="ai_brain_allow_paid",
                help="Standardmäßig AUS (Free-Only, 0 % Kosten). Bei Aktivierung dürfen Paid-Modelle als Fallback laufen.",
            )

            submitted = st.form_submit_button(
                "💾 AI-Brain Optionen speichern",
                type="primary",
                width="stretch",
                disabled=not can_edit,
            )

        if submitted and can_edit and brain is not None:
            try:
                _persist_policy(
                    brain,
                    llm_tier=str(selected_llm),
                    search_tier=str(selected_search),
                    maps_mode=str(selected_maps),
                    allow_paid=bool(allow_paid),
                )
                _clear_widget_state()
                st.session_state["_rules_flash_msg"] = "✅ AI-Brain Optionen gespeichert (Online & Worker synchron)."
                st.session_state["_force_nav_tab"] = "rules"
                st.rerun()
            except Exception as exc:
                st.error(f"Fehler beim Speichern der AI-Brain Optionen: {exc}")
    finally:
        if brain is not None and callable(getattr(brain, "close", None)):
            brain.close()
