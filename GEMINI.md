# Projekt-Spezifika: `research-bot`

*(Globale Clean-Code-, Security-, Lint/Test-, Streamlit- und Git-Regeln gelten über `~/.gemini/config/GEMINI.md`.)*

- **100 % AI-Brain & 1:1 Modus-Mapping:** Sämtliche LLM-, Websearch- und Extraktions-Aufrufe laufen ausschließlich über das zentrale `ai_brain` (`AI_BRAIN_KEY`); die Modi `Free` und `Paid` mappen 1:1 auf die AI-Brain-Tiers (`free` / `paid`) ohne Per-Subtopic Multi-Pass-Loops oder lokales Modell-/Tool-Routing.
- **Schichten:** `src/domain`, `src/security` (YAML-/Input-Whitelist, Sanitization, HMAC-Auth, Brute-Force-Schutz), `src/storage` (`SqlExecutor` + `SqlResearchRepository` für SQLite & Turso Hrana v2), `src/research` (`BrainResearchGateway`, Planner, Single-Pass Investigator + Geo-Smart Maps, Global Fact-Enricher, Synthesizer, Checkpoint-Orchestrator), `src/worker` (GitHub Actions `workflow_dispatch` + Watchdog-Cron & lokaler `ThreadPoolExecutor`), `src/notifications` (Resend/SMTP), `src/ui` (reine Streamlit-Views).
- **Versionierung:** Synchron in `src/__version__.py` und `pyproject.toml`.
