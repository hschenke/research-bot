"""Anwendungsspezifische Exception-Hierarchie für präzise Fehlerbehandlung."""


class ResearchBotError(Exception):
    """Basisklasse für alle fachlichen und technischen Fehler des Research-Bots."""


class InputValidationError(ResearchBotError):
    """Ungültige oder unsichere Benutzereingabe an einer Systemgrenze."""


class SecurityViolationError(ResearchBotError):
    """Verstoß gegen Sicherheitsrichtlinien (z. B. Path Traversal oder unzulässige URL)."""


class StorageError(ResearchBotError):
    """Fehler bei einer Datenbankabfrage oder Persistenzoperation."""


class StorageConnectionError(StorageError):
    """Verbindungsfehler zum Speicher-Backend (Turso Cloud oder SQLite)."""


class LLMProviderError(ResearchBotError):
    """Fehler bei der Kommunikation mit dem zentralen AI-Brain."""


class DispatchError(ResearchBotError):
    """Fehler beim Starten eines Hintergrund-Jobs (z. B. GitHub Actions API)."""


class NotificationError(ResearchBotError):
    """Fehler beim Versenden einer E-Mail-Benachrichtigung."""


class JobCancelledError(ResearchBotError):
    """Signalisiert den regulären Abbruch eines laufenden Recherche-Auftrags durch den Nutzer."""
