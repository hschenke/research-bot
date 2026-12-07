# 🔬 Research-Bot

Ein schlanker, autonomer **Single-Pass Web-Research-Bot**, der zu beliebigen Themen über das zentrale **AI-Brain** (`AI_BRAIN_KEY`) recherchiert, Quellen prüft, kompakte Dossiers sowie interaktive Top-X-Tabellen erstellt und dich **automatisch per E-Mail informiert**.

Aufgebaut auf einer kostenlosen, wartungsfreien Cloud-Architektur (**AI-Brain + GitHub Actions + Streamlit Community Cloud + Turso LibSQL + Resend/SMTP**) mit striktem Fokus auf **Geschwindigkeit, Clean Code und Security**.

---

## 🏗️ Schlanke AI-Brain-Architektur (1:1 Modus ↔ Tier)

```text
┌──────────────────────────────────────────────────────────────────────┐
│  1. Streamlit Web-App (Desktop / Smartphone)                         │
│     • Thema, Format, Modus (Fast / Standard / Deep = AI-Brain Tier)  │
│     • Speichert Auftrag in Turso (`queued`)                          │
│     • Startet lokalen Turbo-Worker (Fast) oder GitHub Actions        │
└───────────────────────────────┬──────────────────────────────────────┘
                                │
                                ▼
┌──────────────────────────────────────────────────────────────────────┐
│  2. Turso Cloud DB (LibSQL via HTTPS Hrana v2) / Lokal: SQLite WAL   │
│     • Atomares Job-Claiming & Checkpointing nach jedem Teilthema     │
│     • Live-Fortschritt (%), Aktivitäts-Log & Heartbeats              │
└───────────────────────────────┬──────────────────────────────────────┘
                                │
                                ▼
┌──────────────────────────────────────────────────────────────────────┐
│  3. Research-Pipeline (100 % AI-Brain · Gesunder Mittelweg)          │
│     • Phase 1: Schlanker Recherche-Plan (Fast 3 · Std 5 · Deep 7)    │
│     • Phase 2 (Deep): 1× Deep-Voranalyse (Primärdaten & Benchmarks)  │
│     • Phase 3: Parallele Web-Recherche + Geo-Smart Maps je Teilthema │
│     • Phase 4 (Std/Deep): 1× Entity-Gap-Audit + 5–8 parallele Detail-│
│       Suchen + selektiver Seitenabruf + 1× Batch-Faktenextraktion    │
│     • Phase 5: Saubere Vergleichstabelle (mit Links) & Steckbriefe   │
│     • Phase 6: Responsive HTML-E-Mail mit signiertem Direkt-Link     │
└──────────────────────────────────────────────────────────────────────┘
```

> 💡 **Lokaler Fallback inklusive:** Ohne GitHub/Turso nutzt der Bot automatisch einen lokalen `ThreadPoolExecutor` mit SQLite (`data/research_bot.db`).

---

## 🛡️ Clean Code & Security Highlights

- **100 % AI-Brain & 1:1 Modus-Verschmelzung (`AI_BRAIN_KEY`)**: Die Recherche-Modi `⚡ Fast`, `🔎 Standard` und `🧠 Deep` steuern das AI-Brain-Tier direkt 1:1. Maps Grounding läuft stets im `Auto (Geo-Smart)`-Modus; hybride Free+Paid-Modelle werden automatisch direkt in die Modi eingemischt, solange aktive Paid-Keys im Vault hinterlegt sind (zentral gesteuert im Bot-Dashboard unter `💰 Verbrauch`).
- **Zero SQL Duplication**: Einheitliches `SqlResearchRepository` über `SqlExecutor` für SQLite (WAL) und Turso Cloud (HTTPS Hrana v2) mit 100 % parametrisierten Queries (`?`).
- **Default-Deny Auth & Brute-Force-Schutz**: Bei gesetztem `APP_PASSWORD` schützt eine Rate-Limited Login-Schranke die App (30-Tage-Session-Cookie); E-Mails enthalten signierte **Read-Only HMAC-Tokens**.
- **Safe Rendering & Secret Hygiene**: Alle Secrets tragen `repr=False`; URLs, Markdown-Links und HTML-E-Mails werden strikt bereinigt.

---

## 📁 Projektstruktur

```text
research-bot/
├── .github/workflows/
│   ├── run_research.yaml          # Hintergrund-Worker (workflow_dispatch + Watchdog-Cron)
│   └── ci.yaml                    # Automatisches Linting (Ruff + Bandit) & Tests (Pytest)
├── config/
│   └── settings.yaml              # Deklarative Fachlogik (Prompts, Stil, Formate, Modus-Profile, Limits)
├── src/
│   ├── config/                    # YAML-Domain-Loader, Konstanten & typisierte AppSettings
│   ├── domain/                    # Enums, Exception-Hierarchie, DomainConfig & Modelle
│   ├── security/                  # Input-/YAML-Validator, URL-Sanitization, HMAC-Auth & Rate-Limiter
│   ├── storage/                   # SqlExecutor (SQLite & Turso) + SqlResearchRepository
│   ├── research/                  # BrainResearchGateway, Planner, Investigator, FactEnricher, Synthesizer, Orchestrator
│   ├── worker/                    # GitHubActionsDispatcher, LocalBackgroundRunner & CLI-Worker
│   ├── notifications/             # Responsiver HTML-Mail-Renderer & Resend/SMTP-Versand
│   └── ui/                        # Schlanke Streamlit-Views inkl. interaktiven Tabellen & Rules-Editor
├── tests/                         # Fokussierte Unit- & Integrationstests
└── streamlit_app.py               # Root-Entrypoint für Streamlit Cloud
```

---

## 🚀 Lokale Einrichtung & Start

```bash
# 1. Abhängigkeiten installieren
uv sync --extra dev

# 2. Umgebungsvariablen konfigurieren
cp .env.example .env
# -> AI_BRAIN_KEY in .env eintragen

# 3. Web-App starten
uv run streamlit run streamlit_app.py
```

### Qualitätssicherung (Tests & Linter)
```bash
uv run --extra dev ruff check .
uv run --extra dev pytest
```

---

## ☁️ Cloud-Setup (0 € / Monat)

1. **Turso Cloud DB**: Datenbank anlegen und `TURSO_URL` + `TURSO_KEY` kopieren.
2. **GitHub Actions Secrets**: `AI_BRAIN_KEY`, `TURSO_URL`, `TURSO_KEY`, `RESEND_API_KEY`, `EMAIL_TO`, `APP_PASSWORD`, `STREAMLIT_APP_URL`.
3. **Streamlit Community Cloud**: Secrets aus `.streamlit/secrets.toml.example` hinterlegen (inkl. `AI_BRAIN_KEY` und `GITHUB_TOKEN`).
