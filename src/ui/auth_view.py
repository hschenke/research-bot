"""Authentifizierungs- und Sitzungssteuerung für die Streamlit-Oberfläche mit 30-Tage-Cookie."""

from __future__ import annotations

import os
import re
from typing import Any
from urllib.parse import unquote

import streamlit as st

from src.config.constants import ADMIN_TOKEN_MAX_AGE_SECONDS, AUTH_COOKIE_NAME
from src.config.settings import AppSettings
from src.domain.enums import AuthRole
from src.security.auth import (
    LoginRateLimiter,
    generate_admin_token,
    resolve_credential_role,
    verify_admin_token,
    verify_readonly_token,
)

_SAFE_ADMIN_TOKEN_PATTERN = re.compile(r"^adm:[0-9]{1,20}:[0-9a-f]{64}$")
_COOKIE_BRIDGE_KEY = "rb_auth_cookie_bridge"

_AUTH_COOKIE_BRIDGE_JS = """
export default function(component) {
    const { data, setStateValue } = component;
    if (!data || !data.name) return;

    const name = data.name;
    const isHttps = (() => {
        if (window.location.protocol === "https:") return true;
        try {
            if (window.top && window.top.location && window.top.location.protocol === "https:") return true;
        } catch (e) {}
        return false;
    })();

    const readCookie = () => {
        const prefix = name + "=";
        const sources = [];
        try {
            if (window.top && window.top.document) sources.push(window.top.document.cookie || "");
        } catch (e) {}
        try {
            sources.push(document.cookie || "");
        } catch (e) {}
        for (const raw of sources) {
            for (const part of raw.split(";")) {
                const trimmed = part.trim();
                if (trimmed.startsWith(prefix)) {
                    const val = trimmed.slice(prefix.length).trim();
                    if (val) return val;
                }
            }
        }
        return "";
    };

    const writeCookie = (token, maxAge) => {
        const exp = new Date(Date.now() + (maxAge * 1000)).toUTCString();
        const cookieStr = name + "=" + token +
            "; path=/; max-age=" + maxAge +
            "; expires=" + exp +
            "; SameSite=Lax" + (isHttps ? "; Secure" : "");
        try {
            if (window.top && window.top.document) window.top.document.cookie = cookieStr;
        } catch (e) {}
        try {
            document.cookie = cookieStr;
        } catch (e) {}
        try { window.localStorage.removeItem(name); } catch (e) {}
        try { if (window.top && window.top.localStorage) window.top.localStorage.removeItem(name); } catch (e) {}
    };

    const clearCookie = () => {
        const expired = name + "=; path=/; max-age=0; expires=Thu, 01 Jan 1970 00:00:00 GMT; SameSite=Lax" +
            (isHttps ? "; Secure" : "");
        try {
            if (window.top && window.top.document) window.top.document.cookie = expired;
        } catch (e) {}
        try {
            document.cookie = expired;
        } catch (e) {}
        try { window.localStorage.removeItem(name); } catch (e) {}
        try { if (window.top && window.top.localStorage) window.top.localStorage.removeItem(name); } catch (e) {}
    };

    if (data.action === "set" && data.token) {
        writeCookie(data.token, Number(data.max_age || 2592000));
        window.__rbLastReportedAuthToken = data.token;
        return;
    }

    if (data.action === "clear") {
        clearCookie();
        if (window.__rbLastReportedAuthToken !== "") {
            window.__rbLastReportedAuthToken = "";
            setStateValue("token", "");
        }
        return;
    }

    if (data.action === "read") {
        const found = readCookie();
        if (window.__rbLastReportedAuthToken !== found) {
            window.__rbLastReportedAuthToken = found;
            setStateValue("token", found);
        }
    }
}
"""

_AUTH_COOKIE_BRIDGE = (
    st.components.v2.component(
        "research_bot_auth_cookie_bridge",
        html="",
        css=":host { display: none !important; }",
        js=_AUTH_COOKIE_BRIDGE_JS,
    )
    if hasattr(st, "components") and hasattr(st.components, "v2")
    else None
)


@st.cache_resource
def _get_rate_limiter() -> LoginRateLimiter:
    """Prozessweiter Rate-Limiter gegen Brute-Force-Passwortversuche."""
    return LoginRateLimiter()


def _mount_cookie_bridge(
    action: str,
    *,
    token: str = "",
) -> str | None:
    """
    Führt Cookie-Operationen direkt im App-DOM über `st.components.v2` aus (Cloud- & Proxy-sicher).
    Gibt bei `action="read"` `None` zurück, solange der Browser noch nicht geantwortet hat,
    `""` falls kein Cookie vorhanden ist, oder das URL-dekodierte Token.
    """
    if _AUTH_COOKIE_BRIDGE is None:
        return ""
    if action == "set" and not _SAFE_ADMIN_TOKEN_PATTERN.match(token):
        return ""
    payload: dict[str, Any] = {
        "action": action,
        "name": AUTH_COOKIE_NAME,
        "max_age": ADMIN_TOKEN_MAX_AGE_SECONDS,
    }
    if action == "set":
        payload["token"] = token
    result = _AUTH_COOKIE_BRIDGE(
        key=_COOKIE_BRIDGE_KEY,
        data=payload,
        default={"token": None},
        on_token_change=lambda: None,
    )
    raw_token = getattr(result, "token", None)
    if raw_token is None:
        return None
    return unquote(str(raw_token)).strip()


def _strip_auth_query_param() -> None:
    """Entfernt `auth` aus den URL-Query-Parametern, damit niemals Admin-Tokens in der URL verbleiben."""
    if "auth" in st.query_params:
        del st.query_params["auth"]


def _read_admin_cookie_token() -> str:
    """Liest und URL-dekodiert das Admin-Cookie defensiv aus `st.context.cookies`."""
    if not (hasattr(st, "context") and hasattr(st.context, "cookies")):
        return ""
    raw_cookie = str(st.context.cookies.get(AUTH_COOKIE_NAME, "") or "").strip()
    if not raw_cookie:
        return ""
    return unquote(raw_cookie).strip()


def determine_session_role(settings: AppSettings) -> AuthRole:
    """
    Ermittelt die aktuelle Berechtigungsrolle nach dem Prinzip Default-Deny:
    - Ohne `APP_PASSWORD`: lokaler Vollzugriff (`ADMIN`).
    - Mit `APP_PASSWORD`:
      - `ADMIN` ausschließlich über Session-State oder signiertes Cookie (`st.context.cookies` oder
        `st.components.v2` Cookie-Bridge für Streamlit Community Cloud) – niemals via URL!
      - `READONLY` über signiertes E-Mail-Lese-Token (`?auth=ro:...`).
      - Sonst `GUEST`.
    """
    st.session_state["_auth_cookie_probe_pending"] = False

    if not settings.app_password:
        return AuthRole.ADMIN

    if st.session_state.get("explicit_logout"):
        return AuthRole.GUEST

    cached_role = st.session_state.get("auth_role")
    if cached_role == AuthRole.ADMIN:
        _strip_auth_query_param()
        return AuthRole.ADMIN
    if cached_role == AuthRole.READONLY:
        return AuthRole.READONLY

    # 1. Signiertes Admin-Cookie aus Streamlit-Request-Kontext prüfen (sofortig auf localhost)
    cookie_token = _read_admin_cookie_token()
    if cookie_token and verify_admin_token(cookie_token, settings.app_password):
        st.session_state["auth_role"] = AuthRole.ADMIN
        _strip_auth_query_param()
        return AuthRole.ADMIN

    # 2. URL-Query-Parameter erlaubt ausschließlich Read-Only-Lese-Tokens (`ro:...`)
    query_token = str(st.query_params.get("auth", "") or "")
    if query_token:
        if verify_readonly_token(query_token, settings.app_password):
            st.session_state["auth_role"] = AuthRole.READONLY
            return AuthRole.READONLY
        # Admin-Tokens, Passwörter oder ungültige Werte sofort aus der URL entfernen und ablehnen
        _strip_auth_query_param()

    # 3. Bidirektionale Cookie-Bridge für Streamlit Community Cloud (Reverse-Proxy strippt HTTP-Cookies)
    bridge_token = _mount_cookie_bridge("read")
    if bridge_token is None:
        if "PYTEST_CURRENT_TEST" not in os.environ:
            st.session_state["_auth_cookie_probe_pending"] = True
        return AuthRole.GUEST
    if bridge_token and verify_admin_token(bridge_token, settings.app_password):
        st.session_state["auth_role"] = AuthRole.ADMIN
        _strip_auth_query_param()
        return AuthRole.ADMIN

    return AuthRole.GUEST


def check_login_gate(settings: AppSettings, current_role: AuthRole) -> bool:
    """Prüft Auth-Gate und synchronisiert das Session-Cookie; rendert ggf. Login-Maske."""
    if not settings.app_password:
        return True

    if current_role == AuthRole.ADMIN:
        _strip_auth_query_param()
        token_to_persist = st.session_state.pop("_pending_cookie_token", None)
        if token_to_persist and st.session_state.get("_persisted_cookie_token") != token_to_persist:
            _mount_cookie_bridge("set", token=token_to_persist)
            st.session_state["_persisted_cookie_token"] = token_to_persist
        return True

    if current_role == AuthRole.READONLY:
        return True

    # Cookie-Löschung erst nach dem Logout-Rerun rendern, damit die Bridge im Browser ausgeführt wird
    if st.session_state.pop("_pending_clear_cookie", False):
        _mount_cookie_bridge("clear")
    elif st.session_state.get("_auth_cookie_probe_pending"):
        # Verhindert kurzes Aufblitzen der Login-Maske während der ~150 ms Cookie-Prüfung nach F5
        st.caption("🔄 Prüfe Sitzung...")
        return False

    st.markdown("### 🔐 Login")
    st.caption("Passwort eingeben (30 Tage Session-Cookie).")
    _render_password_form(settings, form_key="gate_admin_login")
    return False


def render_sidebar_auth_controls(settings: AppSettings, current_role: AuthRole) -> None:
    """Rendert ausschließlich Logout bzw. Admin-Login in der Seitenleiste (ohne Redundanzen)."""
    if not settings.app_password:
        return

    if current_role == AuthRole.ADMIN:
        st.sidebar.divider()
        if st.sidebar.button("🚪 Logout", width="stretch", key="sidebar_logout_btn"):
            _perform_logout()
            st.rerun()
        return

    if current_role == AuthRole.READONLY:
        st.sidebar.divider()
        with st.sidebar.expander("🔑 Admin-Login"):
            _render_password_form(settings, form_key="sidebar_admin_login")


def _render_password_form(settings: AppSettings, form_key: str) -> None:
    limiter = _get_rate_limiter()
    locked, remaining_sec = limiter.is_locked_out()
    if locked:
        st.error(f"Zu viele Versuche. Bitte {remaining_sec}s warten.")
        return

    with st.form(form_key):
        password_input = st.text_input("Passwort", type="password")
        submitted = st.form_submit_button("Login", type="primary", width="stretch")

    if not submitted:
        return

    if resolve_credential_role(password_input, settings.app_password) == AuthRole.ADMIN:
        limiter.reset()
        admin_token = generate_admin_token(settings.app_password)
        st.session_state["auth_role"] = AuthRole.ADMIN
        st.session_state["explicit_logout"] = False
        st.session_state.pop("_pending_clear_cookie", None)
        st.session_state["_pending_cookie_token"] = admin_token
        _strip_auth_query_param()
        st.rerun()
    else:
        limiter.record_failure()
        st.error("Ungültiges Passwort.")


def _perform_logout() -> None:
    st.session_state["auth_role"] = AuthRole.GUEST
    st.session_state["explicit_logout"] = True
    st.session_state["_pending_clear_cookie"] = True
    st.session_state.pop("_pending_cookie_token", None)
    st.session_state.pop("_persisted_cookie_token", None)
    _strip_auth_query_param()

