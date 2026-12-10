"""Authentifizierungs- und Sitzungssteuerung für die Streamlit-Oberfläche mit 30-Tage-Cookie."""

from __future__ import annotations

import re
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


@st.cache_resource
def _get_rate_limiter() -> LoginRateLimiter:
    """Prozessweiter Rate-Limiter gegen Brute-Force-Passwortversuche."""
    return LoginRateLimiter()


def _run_script_iframe(js_code: str) -> None:
    """Führt JavaScript im Browser-Iframe aus (bevorzugt modernes st.iframe)."""
    if hasattr(st, "iframe"):
        st.iframe(js_code, height=1)
    else:
        import streamlit.components.v1 as components

        components.html(js_code, height=0, width=0)


def _inject_auth_cookie_js(token: str) -> None:
    """Schreibt das signierte Admin-Token ausschließlich als Cookie (30 Tage, SameSite=Lax, Secure unter HTTPS)."""
    if not _SAFE_ADMIN_TOKEN_PATTERN.match(token):
        return
    js = f"""
    <script>
    (function() {{
        var isHttps = window.location.protocol === "https:";
        try {{
            if (parent && parent.location && parent.location.protocol === "https:") {{
                isHttps = true;
            }}
        }} catch(e) {{}}
        try {{
            if (top && top.location && top.location.protocol === "https:") {{
                isHttps = true;
            }}
        }} catch(e) {{}}
        var exp = new Date(Date.now() + ({ADMIN_TOKEN_MAX_AGE_SECONDS} * 1000)).toUTCString();
        var cookieStr = "{AUTH_COOKIE_NAME}={token}" +
                        "; path=/; max-age={ADMIN_TOKEN_MAX_AGE_SECONDS}; expires=" + exp +
                        "; SameSite=Lax" + (isHttps ? "; Secure" : "");
        try {{ top.document.cookie = cookieStr; }} catch(e) {{}}
        try {{ parent.document.cookie = cookieStr; }} catch(e) {{}}
        try {{ document.cookie = cookieStr; }} catch(e) {{}}
        try {{ window.localStorage.removeItem("{AUTH_COOKIE_NAME}"); }} catch(e) {{}}
        try {{ parent.window.localStorage.removeItem("{AUTH_COOKIE_NAME}"); }} catch(e) {{}}
        try {{ top.window.localStorage.removeItem("{AUTH_COOKIE_NAME}"); }} catch(e) {{}}
    }})();
    </script>
    """
    _run_script_iframe(js)


def _inject_clear_cookie_js() -> None:
    """Löscht das Auth-Cookie sowie eventuelle Legacy-LocalStorage-Einträge beim Abmelden."""
    js = f"""
    <script>
    (function() {{
        var isHttps = window.location.protocol === "https:";
        try {{
            if (parent && parent.location && parent.location.protocol === "https:") {{
                isHttps = true;
            }}
        }} catch(e) {{}}
        try {{
            if (top && top.location && top.location.protocol === "https:") {{
                isHttps = true;
            }}
        }} catch(e) {{}}
        var expired = "{AUTH_COOKIE_NAME}=; path=/; max-age=0; expires=Thu, 01 Jan 1970 00:00:00 GMT; SameSite=Lax" +
                      (isHttps ? "; Secure" : "");
        try {{ top.document.cookie = expired; }} catch(e) {{}}
        try {{ parent.document.cookie = expired; }} catch(e) {{}}
        try {{ document.cookie = expired; }} catch(e) {{}}
        try {{ window.localStorage.removeItem("{AUTH_COOKIE_NAME}"); }} catch(e) {{}}
        try {{ parent.window.localStorage.removeItem("{AUTH_COOKIE_NAME}"); }} catch(e) {{}}
        try {{ top.window.localStorage.removeItem("{AUTH_COOKIE_NAME}"); }} catch(e) {{}}
    }})();
    </script>
    """
    _run_script_iframe(js)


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
      - `ADMIN` ausschließlich über Session-State oder signiertes Cookie (`AUTH_COOKIE_NAME`) – niemals via URL!
      - `READONLY` über signiertes E-Mail-Lese-Token (`?auth=ro:...`).
      - Sonst `GUEST`.
    """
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

    # 1. Signiertes Admin-Cookie aus Streamlit-Request-Kontext prüfen (nie über URL)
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

    return AuthRole.GUEST


def check_login_gate(settings: AppSettings, current_role: AuthRole) -> bool:
    """Prüft Auth-Gate und synchronisiert das Session-Cookie; rendert ggf. Login-Maske."""
    if not settings.app_password:
        return True

    if current_role == AuthRole.ADMIN:
        _strip_auth_query_param()
        token_to_persist = st.session_state.pop("_pending_cookie_token", None)
        if token_to_persist and st.session_state.get("_persisted_cookie_token") != token_to_persist:
            _inject_auth_cookie_js(token_to_persist)
            st.session_state["_persisted_cookie_token"] = token_to_persist
        return True

    if current_role == AuthRole.READONLY:
        return True

    # Cookie-Löschung erst nach dem Logout-Rerun rendern, damit der Iframe im Browser ausgeführt wird
    if st.session_state.pop("_pending_clear_cookie", False):
        _inject_clear_cookie_js()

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

