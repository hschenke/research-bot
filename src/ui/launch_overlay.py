"""Sofortiges Page-Lock-Overlay für Start-Aktionen (verhindert Mehrfachklicks, gibt bei Live-Fortschritt frei)."""

from __future__ import annotations

import contextlib
import html
from collections.abc import Callable
from typing import TypeVar

import streamlit as st

_T = TypeVar("_T")

_LAUNCH_OVERLAY_CSS = """
<style>
  div[data-testid="stElementContainer"]:has(.rb-lock-backdrop),
  div[data-testid="stElementContainer"]:has(.rb-lock-overlay-card) {
      height: 0 !important;
      margin: 0 !important;
      padding: 0 !important;
      overflow: visible !important;
  }
  html.rb-page-locking,
  html.rb-page-locking body {
      overflow: hidden !important;
  }
  .rb-lock-backdrop,
  #rb-instant-lock-backdrop.active {
      position: fixed;
      inset: 0;
      width: 100vw;
      height: 100vh;
      background-color: rgba(15, 23, 42, 0.45);
      backdrop-filter: blur(5px);
      -webkit-backdrop-filter: blur(5px);
      pointer-events: all;
      cursor: wait;
  }
  .rb-lock-backdrop {
      z-index: 1000010;
  }
  #rb-instant-lock-backdrop {
      display: none;
      z-index: 1000010;
      align-items: center;
      justify-content: center;
      padding: 1rem;
  }
  #rb-instant-lock-backdrop.active {
      display: flex !important;
  }
  #rb-instant-lock-backdrop.priming {
      pointer-events: none !important;
  }
  body:has(#rb-instant-lock-backdrop.active) .rb-lock-backdrop {
      display: none !important;
  }
  body:has(.rb-lock-overlay-card) #rb-instant-lock-backdrop .rb-instant-card {
      display: none !important;
  }
  .rb-instant-card,
  .rb-lock-overlay-card {
      width: min(460px, 92vw);
      background: var(--secondary-background-color, #ffffff);
      color: var(--text-color, #0f172a);
      border: 1px solid rgba(15, 23, 42, 0.14);
      border-radius: 14px;
      padding: 1.15rem 1.3rem;
      box-shadow: 0 20px 50px rgba(15, 23, 42, 0.24);
  }
  .rb-lock-overlay-card {
      position: fixed;
      top: 50%;
      left: 50%;
      transform: translate(-50%, -50%);
      z-index: 1000020;
  }
  .rb-instant-head {
      display: flex;
      align-items: center;
      gap: 0.65rem;
      font-size: 1rem;
      font-weight: 700;
      line-height: 1.3;
  }
  .rb-instant-spinner {
      width: 16px;
      height: 16px;
      flex: 0 0 16px;
      border-radius: 50%;
      border: 2.5px solid rgba(37, 99, 235, 0.22);
      border-top-color: #2563eb;
      animation: rb-spin 0.75s linear infinite;
  }
  .rb-instant-sub {
      font-size: 0.88rem;
      opacity: 0.78;
      margin-top: 0.45rem;
      line-height: 1.45;
  }
  .rb-lock-bar-track {
      width: 100%;
      height: 6px;
      border-radius: 999px;
      background: rgba(148, 163, 184, 0.28);
      overflow: hidden;
      margin-top: 0.75rem;
  }
  .rb-lock-bar-fill {
      height: 100%;
      border-radius: 999px;
      background: #2563eb;
      transition: width 0.22s ease;
  }
  .rb-lock-hint {
      font-size: 0.8rem;
      opacity: 0.66;
      margin-top: 0.5rem;
      line-height: 1.4;
  }
  @keyframes rb-spin {
      to { transform: rotate(360deg); }
  }
  @media (max-width: 640px) {
      .rb-instant-card,
      .rb-lock-overlay-card {
          width: min(420px, 92vw);
          padding: 1rem 1.05rem;
      }
  }
</style>
"""

INSTANT_LOCK_BRIDGE_HTML = """
<script>
(function () {
  if (window.__rbLaunchLockBound) return;
  window.__rbLaunchLockBound = true;
  var BTN_SEL =
    '.st-key-rb_launch_form_benchmark [data-testid="stFormSubmitButton"] button, ' +
    '.st-key-rb_launch_form_research [data-testid="stFormSubmitButton"] button, ' +
    '[class*="st-key-bm_judge_"] button, ' +
    '[class*="st-key-bm_rejudge_"] button';

  function ensureBackdrop() {
    var bd = document.getElementById("rb-instant-lock-backdrop");
    if (!bd) {
      bd = document.createElement("div");
      bd.id = "rb-instant-lock-backdrop";
      bd.setAttribute("aria-hidden", "true");
      bd.innerHTML =
        '<div class="rb-instant-card">' +
        '  <div class="rb-instant-head">' +
        '    <span class="rb-instant-spinner" aria-hidden="true"></span>' +
        '    <span id="rb-instant-title">Starte Ablauf…</span>' +
        '  </div>' +
        '  <div id="rb-instant-sub" class="rb-instant-sub">Eingabe gesperrt – Ablauf wird gestartet, Live-Fortschritt folgt sofort.</div>' +
        '</div>';
      document.body.appendChild(bd);
    }
    return bd;
  }

  function releaseBackdrop() {
    var cur = document.getElementById("rb-instant-lock-backdrop");
    if (cur) {
      cur.classList.remove("active");
      cur.classList.remove("priming");
    }
    document.documentElement.classList.remove("rb-page-locking");
    if (window.__rbLockWatch) {
      clearInterval(window.__rbLockWatch);
      window.__rbLockWatch = null;
    }
    if (window.__rbPrimeTimer) {
      clearTimeout(window.__rbPrimeTimer);
      window.__rbPrimeTimer = null;
    }
    window.__rbPointerOnly = false;
  }

  function showBackdrop(btn, isPointerDown) {
    var bd = ensureBackdrop();
    var titleEl = document.getElementById("rb-instant-title");
    var subEl = document.getElementById("rb-instant-sub");
    var label = (btn.innerText || "Start").trim();
    if (titleEl) titleEl.textContent = label + "…";
    if (subEl) subEl.textContent = "Eingabe gesperrt – Ablauf wird gestartet, Live-Fortschritt folgt sofort.";
    bd.classList.add("active");
    if (isPointerDown) {
      bd.classList.add("priming");
      window.__rbPointerOnly = true;
      if (window.__rbPrimeTimer) clearTimeout(window.__rbPrimeTimer);
      return;
    }
    bd.classList.remove("priming");
    document.documentElement.classList.add("rb-page-locking");
    window.__rbPointerOnly = false;
    if (window.__rbPrimeTimer) {
      clearTimeout(window.__rbPrimeTimer);
      window.__rbPrimeTimer = null;
    }
    if (window.__rbLockWatch) clearInterval(window.__rbLockWatch);
    var seenBusy = false;
    var waitTicks = 0;
    var idleTicks = 0;
    var startedAt = Date.now();
    window.__rbLockWatch = setInterval(function () {
      var cur = document.getElementById("rb-instant-lock-backdrop");
      if (!cur || !cur.classList.contains("active")) {
        releaseBackdrop();
        return;
      }
      if (document.querySelector('[data-testid="stException"]')) {
        releaseBackdrop();
        return;
      }
      var hasOverlay = !!document.querySelector('.rb-lock-overlay-card');
      var isRunning = !!document.querySelector(
        '[data-testid="stStatusWidgetRunningIcon"], [data-test-script-state="running"]'
      );
      var hasStale = !!document.querySelector(
        '[data-testid="stMainBlockContainer"] [data-stale="true"]'
      );
      if (!hasOverlay && (Date.now() - startedAt) > 120000) {
        releaseBackdrop();
        return;
      }
      var busy = hasOverlay || isRunning || hasStale;
      if (busy) {
        seenBusy = true;
        idleTicks = 0;
        return;
      }
      if (seenBusy) {
        if (++idleTicks >= 3) releaseBackdrop();
      } else if (++waitTicks >= 35 || (Date.now() - startedAt) > 12000) {
        releaseBackdrop();
      }
    }, 100);
  }

  document.addEventListener("pointerdown", function (ev) {
    if (ev.button && ev.button !== 0) return;
    var btn = ev.target && ev.target.closest ? ev.target.closest(BTN_SEL) : null;
    if (!btn || btn.disabled) return;
    showBackdrop(btn, true);
  }, true);

  function cancelPrimingIfUnclicked() {
    if (!window.__rbPointerOnly) return;
    if (window.__rbPrimeTimer) clearTimeout(window.__rbPrimeTimer);
    window.__rbPrimeTimer = setTimeout(function () {
      if (window.__rbPointerOnly) releaseBackdrop();
    }, 180);
  }
  document.addEventListener("pointerup", cancelPrimingIfUnclicked, true);
  document.addEventListener("pointercancel", cancelPrimingIfUnclicked, true);

  document.addEventListener("click", function (ev) {
    var btn = ev.target && ev.target.closest ? ev.target.closest(BTN_SEL) : null;
    if (!btn || btn.disabled) return;
    showBackdrop(btn, false);
  }, true);
})();
</script>
"""


def _render_overlay_card_html(title: str, fraction: float, message: str) -> str:
    """Rendert die zentrierte Statuskarte als reines Leaf-HTML (XSS-sicher, ohne Container-Kollision)."""
    pct = int(round(max(0.0, min(1.0, float(fraction))) * 100))
    safe_title = html.escape(title)
    safe_message = html.escape(message)
    return (
        '<div class="rb-lock-overlay-card" role="status" aria-live="polite">'
        '  <div class="rb-instant-head">'
        '    <span class="rb-instant-spinner" aria-hidden="true"></span>'
        f'    <span>{safe_title}</span>'
        "  </div>"
        f'  <div class="rb-instant-sub">{safe_message}</div>'
        '  <div class="rb-lock-bar-track">'
        f'    <div class="rb-lock-bar-fill" style="width: {pct}%;"></div>'
        "  </div>"
        '  <div class="rb-lock-hint">Eingabe kurz gesperrt – danach folgt direkt der Live-Fortschritt.</div>'
        "</div>"
    )


def get_launch_overlay_css() -> str:
    """Liefert das statische CSS für das Page-Lock-Overlay (Desktop & Mobile)."""
    return _LAUNCH_OVERLAY_CSS


def render_launch_lock_bridge() -> None:
    """Aktiviert den sofortigen 0-ms-Klick-Blocker für Start- und KI-Vergleichs-Buttons."""
    with contextlib.suppress(TypeError):
        st.html(INSTANT_LOCK_BRIDGE_HTML, unsafe_allow_javascript=True)


def run_with_page_lock(
    title: str,
    initial_text: str,
    work_fn: Callable[[Callable[[float, str], None]], _T],
) -> _T:
    """Sperrt die Seite mit Blur-Backdrop & Statuskarte und gibt sie bei Abschluss oder Fehler sofort frei."""
    backdrop_slot = st.empty()
    overlay_slot = st.empty()
    try:
        backdrop_slot.markdown('<div class="rb-lock-backdrop" aria-hidden="true"></div>', unsafe_allow_html=True)
        overlay_slot.markdown(_render_overlay_card_html(title, 0.12, initial_text), unsafe_allow_html=True)

        def _on_progress(fraction: float, message: str) -> None:
            overlay_slot.markdown(_render_overlay_card_html(title, fraction, message), unsafe_allow_html=True)

        return work_fn(_on_progress)
    finally:
        overlay_slot.empty()
        backdrop_slot.empty()
