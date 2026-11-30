"""Security-Tests: Path-Traversal, Input-Validierung, XSS-Sanitization, Auth & Secret-Hygiene."""

from __future__ import annotations

from pathlib import Path

import pytest
from src.config.settings import AppSettings
from src.domain.enums import AuthRole, ResearchDepth
from src.domain.exceptions import InputValidationError, SecurityViolationError
from src.security.auth import (
    LoginRateLimiter,
    generate_admin_token,
    generate_readonly_token,
    resolve_credential_role,
    verify_admin_token,
    verify_readonly_token,
)
from src.security.sanitization import (
    resolve_safe_path,
    sanitize_display_url,
    sanitize_markdown_links,
    validate_email_address,
    validate_research_request,
)


class TestSanitizationAndValidation:
    def test_blocks_path_traversal(self, tmp_path: Path) -> None:
        with pytest.raises(SecurityViolationError):
            resolve_safe_path(tmp_path, "../../outside_secret.txt")

    def test_resolves_valid_nested_path(self, tmp_path: Path) -> None:
        resolved = resolve_safe_path(tmp_path, "data/research_bot.db")
        assert resolved.is_relative_to(tmp_path.resolve())

    def test_sanitizes_xss_urls_and_markdown_links(self) -> None:
        assert sanitize_display_url("javascript:alert(1)") == "#"
        assert sanitize_display_url("data:text/html,<script>alert(1)</script>") == "#"
        assert sanitize_display_url("https://example.com/clean") == "https://example.com/clean"

        dirty_md = "Siehe [Böser Link](javascript:alert(1)) und [Guter Link](https://example.com/ok)."
        cleaned_md = sanitize_markdown_links(dirty_md)
        assert "javascript:" not in cleaned_md
        assert "[Guter Link](https://example.com/ok)" in cleaned_md

    def test_validates_email_and_research_request(self) -> None:
        assert validate_email_address("user.name@domain.de") == "user.name@domain.de"
        assert validate_email_address("") == ""

        with pytest.raises(InputValidationError):
            validate_email_address("kein_at_zeichen.de")
        with pytest.raises(InputValidationError):
            validate_research_request(topic="ab")

        req = validate_research_request(
            topic="  Quantencomputing Fortschritte\x00 2026  ",
            focus_instructions="Hardware & Fehlerkorrektur",
            depth=ResearchDepth.DEEP,
            language="de",
            notify_email="test@firma.de",
        )
        assert req.topic == "Quantencomputing Fortschritte 2026"
        assert req.depth == ResearchDepth.DEEP
        assert req.allow_paid is False

        paid_req = validate_research_request(
            topic="Marktanalyse Halbleiter 2026",
            allow_paid=True,
        )
        assert paid_req.allow_paid is True

        with pytest.raises(InputValidationError):
            validate_research_request(topic="Gültiges Thema", language="invalid")


class TestAuthenticationAndSecretHygiene:
    def test_admin_and_readonly_tokens_strictly_separated(self) -> None:
        secret_pw = "SuperGeheim!2026"
        admin_tok = generate_admin_token(secret_pw)
        readonly_tok = generate_readonly_token(secret_pw)

        assert verify_admin_token(admin_tok, secret_pw) is True
        assert verify_readonly_token(readonly_tok, secret_pw) is True
        assert verify_admin_token(readonly_tok, secret_pw) is False
        assert resolve_credential_role(readonly_tok, secret_pw) == AuthRole.READONLY
        assert resolve_credential_role(admin_tok, secret_pw) == AuthRole.ADMIN
        assert resolve_credential_role("falsch", secret_pw) == AuthRole.GUEST

    def test_expired_admin_token_is_rejected(self) -> None:
        secret_pw = "SuperGeheim!2026"
        old_token = generate_admin_token(secret_pw, issued_at=1_000_000)
        assert verify_admin_token(old_token, secret_pw) is False

    def test_rate_limiter_locks_out_brute_force(self) -> None:
        limiter = LoginRateLimiter(max_attempts=3, lockout_seconds=60)
        assert limiter.is_locked_out("ip1")[0] is False
        limiter.record_failure("ip1")
        limiter.record_failure("ip1")
        assert limiter.is_locked_out("ip1")[0] is False
        limiter.record_failure("ip1")
        locked, remaining = limiter.is_locked_out("ip1")
        assert locked is True
        assert remaining > 0
        limiter.reset("ip1")
        assert limiter.is_locked_out("ip1")[0] is False

    def test_app_settings_never_expose_secrets_in_repr(self) -> None:
        settings = AppSettings(
            turso_auth_token="ey_SUPER_SECRET_TURSO",
            resend_api_key="re_SUPER_SECRET_RESEND",
            github_token="ghp_SUPER_SECRET_GITHUB",
            app_password="MY_SECRET_PASSWORD",
            smtp_password="MY_SMTP_PASSWORD",
        )
        rendered = repr(settings)
        assert "ey_SUPER_SECRET_TURSO" not in rendered
        assert "re_SUPER_SECRET_RESEND" not in rendered
        assert "ghp_SUPER_SECRET_GITHUB" not in rendered
        assert "MY_SECRET_PASSWORD" not in rendered
        assert "MY_SMTP_PASSWORD" not in rendered
