"""Startet und beendet langlaufende Recherche-Jobs (>1h) über die GitHub Actions REST API."""

from __future__ import annotations

import logging

import requests

from src.config.constants import GITHUB_API_TIMEOUT_SECONDS, GITHUB_CANCEL_TIMEOUT_SECONDS
from src.config.settings import AppSettings
from src.domain.exceptions import DispatchError

logger = logging.getLogger(__name__)


class GitHubActionsDispatcher:
    """Steuert `.github/workflows/run_research.yaml` via `workflow_dispatch` und Run-Abbruch."""

    def __init__(self, settings: AppSettings) -> None:
        self._settings = settings

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._settings.github_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ResearchBot/0.3",
        }

    def trigger_workflow(self, job_id: str) -> None:
        """Löst für `job_id` asynchron einen isolierten GitHub-Actions-Runner aus."""
        if not self._settings.has_github_worker_configured:
            raise DispatchError("GitHub-Worker ist nicht vollständig konfiguriert (Token/Repo fehlt).")

        repo = self._settings.github_repo.strip("/")
        workflow = self._settings.github_workflow_file.strip()
        endpoint = f"https://api.github.com/repos/{repo}/actions/workflows/{workflow}/dispatches"

        try:
            response = requests.post(
                endpoint,
                headers=self._headers(),
                json={
                    "ref": self._settings.github_branch,
                    "inputs": {"job_id": job_id.strip()},
                },
                timeout=GITHUB_API_TIMEOUT_SECONDS,
            )
        except requests.RequestException as exc:
            raise DispatchError(f"Verbindung zur GitHub Actions API fehlgeschlagen: {exc}") from exc

        if response.status_code != 204:
            raise DispatchError(
                f"GitHub Actions Dispatch abgelehnt (HTTP {response.status_code}). "
                "Bitte Token-Berechtigung `actions: write` und Workflow-Datei prüfen."
            )

        logger.info("GitHub Actions Workflow '%s' für Job '%s' gestartet.", workflow, job_id)

    def cancel_workflow_for_worker_with_status(
        self,
        worker_id: str,
        timeout_seconds: float = GITHUB_CANCEL_TIMEOUT_SECONDS,
    ) -> tuple[bool, str]:
        """Beendet einen laufenden GitHub-Actions-Run und liefert `(ok, statusmeldung)`."""
        if not self._settings.has_github_worker_configured:
            return False, "GitHub-Token oder Repository fehlt für den Cloud-Abbruch."

        clean_worker = (worker_id or "").strip()
        if not clean_worker.startswith("gh-run-"):
            return False, "Worker-ID gehört zu keinem GitHub-Actions-Run."

        run_id = clean_worker.removeprefix("gh-run-").strip()
        if not run_id.isdigit():
            return False, f"Ungültige GitHub Run-ID '{run_id}'."

        repo = self._settings.github_repo.strip("/")
        endpoint = f"https://api.github.com/repos/{repo}/actions/runs/{run_id}/cancel"

        try:
            response = requests.post(
                endpoint,
                headers=self._headers(),
                timeout=timeout_seconds,
            )
            if response.status_code in {202, 409}:
                logger.info("GitHub Actions Run '%s' erfolgreich zum Abbruch signalisiert.", run_id)
                return True, ""
            logger.warning(
                "GitHub Actions Run-Cancel für '%s' antwortete mit HTTP %s.",
                run_id,
                response.status_code,
            )
            return False, (
                f"GitHub Actions Run #{run_id} konnte nicht per API gestoppt werden "
                f"(HTTP {response.status_code}). Worker bricht über Datenbank-Flag ab."
            )
        except requests.RequestException as exc:
            logger.warning("GitHub Actions Run-Cancel für '%s' fehlgeschlagen: %s", run_id, exc)
            return False, f"GitHub Actions Run-Cancel fehlgeschlagen: {exc}"

    def cancel_workflow_for_worker(self, worker_id: str) -> bool:
        """Beendet einen laufenden GitHub-Actions-Run anhand seiner `gh-run-<id>` Kennung."""
        ok, _ = self.cancel_workflow_for_worker_with_status(worker_id)
        return ok
