"""Laden, Zusammenführen (Diff/Merge) und sicheres Rendern der Fachlogik-Konfiguration."""

from __future__ import annotations

import functools
import logging
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from src.domain.domain_config import DomainConfig

logger = logging.getLogger(__name__)

PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent.parent
DEFAULT_SETTINGS_YAML_PATH: Path = PROJECT_ROOT / "config" / "settings.yaml"
_PLACEHOLDER_PATTERN = re.compile(r"\{([a-z][a-z0-9_]*)\}")

_LEGACY_ROOT_KEYS: tuple[str, ...] = (
    "default_model",
    "available_models",
    "model_routing",
    "enable_deep_research_agent",
)
_LEGACY_DEPTH_KEYS: tuple[str, ...] = (
    "estimated_duration_label",
    "max_urls_per_subtopic",
    "followup_rounds",
    "single_pass",
    "use_deep_research_agent",
    "deep_agent_name",
    "prefer_deep_model",
    "inter_step_pause_seconds",
    "enable_deep_verification",
)
_LEGACY_LIMIT_KEYS: tuple[str, ...] = (
    "max_open_questions_per_followup",
    "max_chars_per_scraped_page",
)
_LEGACY_PROMPT_KEYS: tuple[str, ...] = (
    "investigator_consolidation_system_prompt",
    "investigator_consolidation_user_prompt",
    "investigator_followup_user_prompt",
    "investigator_quick_system_prompt",
    "investigator_quick_user_prompt",
    "deep_baseline_fallback_system_prompt",
    "deep_verification_system_prompt",
    "deep_verification_user_prompt",
)


@functools.lru_cache(maxsize=4)
def _load_default_domain_config_cached(resolved_path: str, mtime_ns: int) -> DomainConfig:
    """Liest und validiert `settings.yaml`; Cache-Key enthält `mtime_ns` für sichere Hot-Reloads."""
    _ = mtime_ns
    target = Path(resolved_path)
    content = target.read_text(encoding="utf-8")
    parsed = yaml.safe_load(content)
    if not isinstance(parsed, dict):
        raise ValueError(f"Konfigurationsdatei '{target}' enthält kein gültiges YAML-Objekt.")
    return DomainConfig.model_validate(parsed)


def load_default_domain_config(yaml_path: Path | None = None) -> DomainConfig:
    """Lädt und validiert die Standard-Fachlogik aus `config/settings.yaml` (mtime-sicher gecacht)."""
    target = (yaml_path or DEFAULT_SETTINGS_YAML_PATH).resolve()
    mtime_ns = target.stat().st_mtime_ns
    return _load_default_domain_config_cached(str(target), mtime_ns)


load_default_domain_config.cache_clear = _load_default_domain_config_cached.cache_clear  # type: ignore[attr-defined]


def deep_merge_dicts(base: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    """Führt verschachtelte Konfigurations-Dictionaries rekursiv und seiteneffektfrei zusammen."""
    merged = dict(base)
    for key, val in overrides.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge_dicts(merged[key], val)
        else:
            merged[key] = val
    return merged


def compute_config_overrides(
    default_cfg: DomainConfig,
    custom_cfg: DomainConfig,
) -> dict[str, Any]:
    """Berechnet nur die tatsächlich gegenüber `settings.yaml` veränderten Felder (Diff)."""
    base_dict = default_cfg.model_dump(mode="json")
    custom_dict = custom_cfg.model_dump(mode="json")
    return _diff_nested_dicts(base_dict, custom_dict)


def _diff_nested_dicts(base: dict[str, Any], custom: dict[str, Any]) -> dict[str, Any]:
    diff: dict[str, Any] = {}
    for key, val in custom.items():
        if key not in base:
            diff[key] = val
        elif isinstance(val, dict) and isinstance(base[key], dict) and key != "report_formats":
            sub_diff = _diff_nested_dicts(base[key], val)
            if sub_diff:
                diff[key] = sub_diff
        elif val != base[key]:
            diff[key] = val
    return diff


_LEGACY_DEPTH_TO_CURRENT: dict[str, str] = {
    "free": "free",
    "fast": "free",
    "quick": "free",
    "paid": "paid",
    "standard": "paid",
    "deep": "paid",
    "exhaustive": "paid",
}


def sanitize_legacy_overrides(overrides: dict[str, Any]) -> dict[str, Any]:
    """Bereinigt veraltete Konfigurationsschlüssel (`fast`/`quick`→`free`, `standard`/`deep`/`exhaustive`→`paid`)."""
    cleaned = {k: v for k, v in overrides.items() if k not in _LEGACY_ROOT_KEYS}
    raw_default_depth = str(cleaned.get("default_depth") or "").strip().lower()
    if raw_default_depth in _LEGACY_DEPTH_TO_CURRENT:
        cleaned["default_depth"] = _LEGACY_DEPTH_TO_CURRENT[raw_default_depth]

    raw_profiles = cleaned.get("depth_profiles")
    if isinstance(raw_profiles, dict):
        next_profiles: dict[str, Any] = {}
        # Prioritätsreihenfolge: explizite neue Keys überschreiben Legacy-Keys nicht versehentlich.
        priority = {"free": 3, "fast": 2, "quick": 1, "paid": 3, "standard": 2}
        seen_priority: dict[str, int] = {}
        for depth_key, profile_val in raw_profiles.items():
            norm_key = str(depth_key).strip().lower()
            if norm_key in {"deep", "exhaustive"}:
                continue
            target_key = _LEGACY_DEPTH_TO_CURRENT.get(norm_key)
            if not target_key:
                continue
            key_prio = priority.get(norm_key, 0)
            if key_prio < seen_priority.get(target_key, -1):
                continue
            seen_priority[target_key] = key_prio
            if isinstance(profile_val, dict):
                next_profiles[target_key] = {
                    k: v for k, v in profile_val.items() if k not in _LEGACY_DEPTH_KEYS
                }
            else:
                next_profiles[target_key] = profile_val
        cleaned["depth_profiles"] = next_profiles

    raw_limits = cleaned.get("limits")
    if isinstance(raw_limits, dict):
        cleaned["limits"] = {k: v for k, v in raw_limits.items() if k not in _LEGACY_LIMIT_KEYS}

    raw_prompts = cleaned.get("prompts")
    if isinstance(raw_prompts, dict):
        prompts_copy = dict(raw_prompts)
        if "investigator_quick_system_prompt" in prompts_copy and "investigator_system_prompt" not in prompts_copy:
            prompts_copy["investigator_system_prompt"] = prompts_copy["investigator_quick_system_prompt"]
        if "investigator_quick_user_prompt" in prompts_copy and "investigator_user_prompt" not in prompts_copy:
            prompts_copy["investigator_user_prompt"] = prompts_copy["investigator_quick_user_prompt"]
        if "deep_baseline_fallback_system_prompt" in prompts_copy and "deep_baseline_system_prompt" not in prompts_copy:
            prompts_copy["deep_baseline_system_prompt"] = prompts_copy["deep_baseline_fallback_system_prompt"]
        cleaned["prompts"] = {k: v for k, v in prompts_copy.items() if k not in _LEGACY_PROMPT_KEYS}

    return cleaned


def _unify_depth_profiles(merged_dict: dict[str, Any]) -> None:
    """Synchronisiert gespeicherte `free`- und `paid`-Regeln auf die gemeinsame Basis (einziger Unterschied: Tier)."""
    profiles = merged_dict.get("depth_profiles")
    if not isinstance(profiles, dict):
        return
    free_prof = profiles.get("free")
    paid_prof = profiles.get("paid")
    if not (isinstance(free_prof, dict) and isinstance(paid_prof, dict)):
        return
    free_label = free_prof.get("label", "🆓 Free")
    shared_rules = {k: v for k, v in paid_prof.items() if k != "label"}
    profiles["free"] = {"label": free_label, **shared_rules}


def merge_domain_config(
    default_cfg: DomainConfig,
    overrides: dict[str, Any] | None,
) -> DomainConfig:
    """Wendet gespeicherte Web-App-Anpassungen typsicher auf die Datei-Standardwerte an."""
    if not overrides:
        return default_cfg
    base_dict = default_cfg.model_dump(mode="json")
    sanitized_overrides = sanitize_legacy_overrides(overrides)
    merged_dict = deep_merge_dicts(base_dict, sanitized_overrides)
    _unify_depth_profiles(merged_dict)
    try:
        return DomainConfig.model_validate(merged_dict)
    except Exception as exc:
        logger.warning("Gespeicherte Fachlogik-Anpassungen ungültig (%s) – nutze Standardwerte.", exc)
        return default_cfg


def dump_domain_config_yaml(config: DomainConfig) -> str:
    """Serialisiert ein `DomainConfig`-Objekt in gut lesbares UTF-8-YAML."""
    payload = config.model_dump(mode="json")
    return yaml.safe_dump(
        payload,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
        width=110,
    )


def render_prompt_template(
    template: str,
    variables: Mapping[str, str | int | float],
) -> str:
    """
    Ersetzt `{platzhalter}` sicher und absturzfrei ohne Python `.format()`.
    Unbekannte geschweifte Klammern (z. B. JSON-Beispiele im Prompt) bleiben unverändert,
    und Attributzugriffe (Format-String-Injection) sind strukturell ausgeschlossen.
    """

    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key in variables:
            return str(variables[key])
        return match.group(0)

    return _PLACEHOLDER_PATTERN.sub(_replace, template).strip()
