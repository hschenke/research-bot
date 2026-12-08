"""Zentrale technische Konstanten; sämtliche Fachlogik wird deklarativ aus `settings.yaml` geladen."""

from src.config.domain_loader import load_default_domain_config
from src.domain.enums import ResearchDepth
from src.domain.models import DepthProfile

_DEFAULT_DOMAIN = load_default_domain_config()

# --- Job-Resilienz, Heartbeats & Live-UI ---
MAX_AUTO_JOB_RESUMES: int = 2
FAST_RESUME_COOLDOWN_SECONDS: float = 1.0
AUTO_RESUME_COOLDOWN_SECONDS: float = 4.0
CANCEL_POLL_SLICE_SECONDS: float = 0.2
CANCEL_WATCH_INTERVAL_SECONDS: float = 2.0
CLI_CANCEL_HARD_EXIT_GRACE_SECONDS: float = 2.5
HEARTBEAT_INTERVAL_SECONDS: float = 15.0
AUTO_RECOVERY_CHECK_INTERVAL_SECONDS: float = 30.0
UI_LIVE_REFRESH_INTERVAL: str = "3s"

# --- Netzwerk- & Sicherheits-Limits ---
TURSO_HTTP_TIMEOUT_SECONDS: float = 20.0
EMAIL_HTTP_TIMEOUT_SECONDS: float = 15.0
GITHUB_API_TIMEOUT_SECONDS: float = 12.0
GITHUB_CANCEL_TIMEOUT_SECONDS: float = 5.0
DEFAULT_HTTP_RETRIES: int = 2
RETRY_BACKOFF_BASE_SECONDS: float = 1.0
MAX_CONFIG_YAML_BYTES: int = 100_000
ALLOWED_URL_SCHEMES: frozenset[str] = frozenset({"http", "https"})

# --- Datenbank & Job-Verwaltung ---
DEFAULT_SQLITE_REL_PATH: str = "data/research_bot.db"
SQLITE_BUSY_TIMEOUT_MS: int = 10_000
TURSO_BATCH_SIZE: int = 40
MAX_PROGRESS_LOG_ENTRIES: int = 60
DEFAULT_STALE_JOB_MINUTES: int = _DEFAULT_DOMAIN.stale_job_timeout_minutes
DEFAULT_JOBS_LIST_LIMIT: int = 50
DEFAULT_REPORTS_LIST_LIMIT: int = 50
DEFAULT_MAX_CONCURRENT_LOCAL_JOBS: int = _DEFAULT_DOMAIN.max_concurrent_local_jobs

# --- Security & Authentifizierung ---
ADMIN_TOKEN_MAX_AGE_SECONDS: int = 2_592_000  # 30 Tage persistente Session
CLOCK_SKEW_TOLERANCE_SECONDS: int = 60
MAX_FAILED_LOGIN_ATTEMPTS: int = 5
LOGIN_LOCKOUT_SECONDS: int = 300  # 5 Minuten Sperre nach Fehlversuchen
AUTH_COOKIE_NAME: str = "research_bot_admin_token"

# --- Validierungsgrenzen ---
MIN_TOPIC_LENGTH: int = 3
MAX_TOPIC_LENGTH: int = 300
MAX_FOCUS_LENGTH: int = 2_000
MAX_EMAIL_LENGTH: int = 254

# --- Standard-Recherche-Tiefen-Profile (geladen aus config/settings.yaml) ---
DEPTH_PROFILES: dict[ResearchDepth, DepthProfile] = _DEFAULT_DOMAIN.to_depth_profiles_map()
