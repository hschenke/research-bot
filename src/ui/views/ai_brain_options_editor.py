"""Unter-Tab für globale AI-Brain Optionen (Fast/Standard/Deep, Maps Grounding & Free/Paid)."""

from __future__ import annotations

import logging
from dataclasses import dataclass

import streamlit as st

from src.domain.enums import AuthRole
from src.research.brain_client import (
    BRAIN_CALLER_NAME,
    connect_ai_brain,
    is_ai_brain_configured,
)

logger = logging.getLogger(__name__)

_SNAPSHOT_CACHE_KEY: str = "_ai_brain_policy_snapshot"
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


def _offline_policy_snapshot(*, error_detail: str = "") -> _BrainPolicySnapshot:
    """Liefert den kostenfreien Standardzustand, solange AI-Brain nicht verbunden ist."""
    llm_tier, search_tier, maps_mode, allow_paid = "deep", "standard", "auto", False
    try:
        from ai_brain import default_app_policy

        default_pol = default_app_policy(BRAIN_CALLER_NAME)
        llm_tier = str(default_pol.llm_tier.value)
        search_tier = str(default_pol.search_tier.value)
        maps_mode = str(default_pol.maps_mode)
        allow_paid = bool(default_pol.allow_paid)
    except Exception as exc:
        logger.debug("Default-Policy-Fallback verwendet: %s", exc)
    return _BrainPolicySnapshot(
        is_online=False,
        backend_name="Offline",
        llm_tier=llm_tier if llm_tier in _TIER_OPTIONS else "deep",
        search_tier=search_tier if search_tier in _TIER_OPTIONS else "standard",
        maps_mode=maps_mode if maps_mode in _MAPS_OPTIONS else "auto",
        allow_paid=allow_paid,
        error_detail=error_detail,
    )


def _fetch_brain_policy_snapshot() -> _BrainPolicySnapshot:
    """Verbindet sich bei gesetztem `AI_BRAIN_KEY`, liest `get_app_policy()` und schließt sofort."""
    if not is_ai_brain_configured():
        return _offline_policy_snapshot()

    brain = None
    try:
        brain = connect_ai_brain(caller=BRAIN_CALLER_NAME)
        policy = brain.get_app_policy()
        llm_val = str(getattr(policy.llm_tier, "value", policy.llm_tier)).strip().lower()
        search_val = str(getattr(policy.search_tier, "value", policy.search_tier)).strip().lower()
        maps_val = str(getattr(policy, "maps_mode", "auto")).strip().lower()
        return _BrainPolicySnapshot(
            is_online=True,
            backend_name=str(getattr(brain, "backend_name", "Turso") or "Turso"),
            llm_tier=llm_val if llm_val in _TIER_OPTIONS else "deep",
            search_tier=search_val if search_val in _TIER_OPTIONS else "standard",
            maps_mode=maps_val if maps_val in _MAPS_OPTIONS else "auto",
            allow_paid=bool(getattr(policy, "allow_paid", False)),
        )
    except Exception as exc:
        logger.warning("AI-Brain Optionen nicht erreichbar: %s", exc)
        return _offline_policy_snapshot(error_detail=str(exc))
    finally:
        if brain is not None and callable(getattr(brain, "close", None)):
            brain.close()


def _get_cached_snapshot() -> _BrainPolicySnapshot:
    """Cached den Policy-Status pro Session, damit Rules-Tab-Klicks nicht blockieren."""
    cached = st.session_state.get(_SNAPSHOT_CACHE_KEY)
    if isinstance(cached, _BrainPolicySnapshot):
        return cached
    loaded = _fetch_brain_policy_snapshot()
    st.session_state[_SNAPSHOT_CACHE_KEY] = loaded
    return loaded


def _save_policy_remote(
    *,
    llm_tier: str,
    search_tier: str,
    maps_mode: str,
    allow_paid: bool,
) -> None:
    """Speichert `AppBrainPolicy` zentral in Turso (synchron für UI & GitHub Actions Worker)."""
    from ai_brain import AppBrainPolicy, BrainTier

    brain = connect_ai_brain(caller=BRAIN_CALLER_NAME)
    try:
        updated_policy = AppBrainPolicy(
            llm_tier=BrainTier(llm_tier),
            search_tier=BrainTier(search_tier),
            maps_mode=maps_mode,
            allow_paid=bool(allow_paid),
        )
        brain.set_app_policy(updated_policy)
    finally:
        if callable(getattr(brain, "close", None)):
            brain.close()


def _clear_policy_state() -> None:
    st.session_state.pop(_SNAPSHOT_CACHE_KEY, None)
    for key in _WIDGET_KEYS:
        st.session_state.pop(key, None)


def render_ai_brain_options_tab(role: AuthRole) -> None:
    """Rendert den Unter-Tab `🧠 AI-Brain Optionen` mit Online/Offline-Status und Policy-Formular."""
    is_admin = role == AuthRole.ADMIN
    snapshot = _get_cached_snapshot()

    budget_label = "Paid" if snapshot.allow_paid else "Free"
    col_status, col_refresh = st.columns([4.2, 0.8], vertical_alignment="center")
    with col_status:
        if snapshot.is_online:
            st.caption(
                f"🟢 **Online** (`{snapshot.backend_name}`) · Budget: **{budget_label}** · Sync: UI & Worker"
            )
        else:
            st.caption("🔴 **Offline** · `AI_BRAIN_KEY` erforderlich")
    with col_refresh:
        if st.button("🔄", key="btn_refresh_brain_policy", help="Status neu laden", width="stretch"):
            _clear_policy_state()
            st.rerun()

    if not snapshot.is_online:
        if snapshot.error_detail:
            st.warning(f"AI-Brain aktuell nicht erreichbar ({snapshot.error_detail}).")
        else:
            st.info("Setze `AI_BRAIN_KEY` in `.env`, `st.secrets` oder GitHub Actions Secrets.")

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

    if submitted and can_edit:
        try:
            _save_policy_remote(
                llm_tier=str(selected_llm),
                search_tier=str(selected_search),
                maps_mode=str(selected_maps),
                allow_paid=bool(allow_paid),
            )
            _clear_policy_state()
            st.session_state["_rules_flash_msg"] = "✅ AI-Brain Optionen gespeichert (Online & Worker synchron)."
            st.session_state["_force_nav_tab"] = "rules"
            st.rerun()
        except Exception as exc:
            st.error(f"Fehler beim Speichern der AI-Brain Optionen: {exc}")
