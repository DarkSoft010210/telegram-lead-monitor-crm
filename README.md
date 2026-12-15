# Telegram Lead Monitor & Interactive CRM Bot

![Tests](https://img.shields.io/badge/pytest-7_passed-2ea44f?style=flat-square&logo=pytest&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.11+-3776AB?style=flat-square&logo=python&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-WAL-003B57?style=flat-square&logo=sqlite&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Ready-2496ED?style=flat-square&logo=docker&logoColor=white)

Production-tested Python pipeline that collects freelance project leads from 30+ live sources (public Telegram channels, RSS feeds, HTML/JSON exchanges), removes duplicates & spam locally, scores qualified leads via LLM with dynamic pricing benchmarks, and delivers an **interactive Telegram Bot CRM** for browsing and managing leads without auto-spamming clients.

## Architecture

```mermaid
flowchart LR
    A["Telegram t.me/s/ + RSS + HTML/JSON"] --> B["Dual SHA-256 Dedup (SQLite WAL)"]
    B --> C["Stage-1 Zero-Cost Regex Filter"]
    C -->|"Dropped (HR / Spam / Paywalls)"| D[("Archived")]
    C -->|"Project-Only Niche Match"| E["Stage-2 LLM Scorer (OpenRouter/Gemini/OpenAI + 429 Cooldown)"]
    E -->|"Score >= 7 + Golden Budget Rule"| F["Telegram Bot CRM (Inline Buttons, Urgency, Statuses)"]
```

## Key Engineering Highlights
- **Multi-Source Collectors (`scripts/collectors/`):** Scrapes public `t.me/s/` web previews with randomized polite jitter, RSS feeds, embedded JSON exchanges, and verifies live SPA pages to filter out deleted 404 listings automatically.
- **Dual SHA-256 Deduplication (`scripts/storage.py`):** Prevents repeat notifications using both canonicalized URL hashes (stripping UTM/tracking params) and normalized alphanumeric text fingerprints.
- **2-Stage Cost Optimization (`scripts/filter_local.py`, `scripts/scorer.py`):**
  - *Stage 1 (Free):* Drops full-time/HR vacancies, self-promo ads, aggregator paywalls, and out-of-niche posts before calling any LLM API.
  - *Stage 2 (LLM + Cooldown):* Scores 1–10 with structured JSON output, automatic 5-minute model cooldown on HTTP 429, and programmatic **Golden Client-Budget Rule** enforcement.
- **Interactive Telegram Bot CRM (`scripts/bot_ui.py`, `scripts/notifier.py`):**
  - Browse non-repeating `Inbox`, `Replied`, `In Progress`, `Hot`, and `Done` buckets via reply & inline keyboards.
  - 1-click status updates, urgency toggle (`🔥 Hot` / `⏳ Normal` with negation-aware auto-detection), on-demand scrape trigger (`🔄`), and automatic direct `@username` contact button.
- **Human-in-the-Loop Safety:** Strictly read-only collection — never auto-DMs clients or auto-submits bids.

## What this demo shows

A freelance listing travels through three steps: a local filter drops staff vacancies and irrelevant posts; optional LLM scoring ranks the remaining leads; the Telegram inbox lets you review and manually change their status. The bot alerts its owner about relevant listings; it does not publish bids or message prospective clients.

Run the offline demo with Python 3.10+ and no dependencies or credentials:

```bash
python scripts/demo_crm_offline.py
```

Four synthetic listings go through the real local filter and both deduplication checks. One reaches Inbox, two duplicates are skipped, and a staff vacancy is filtered. The demo then moves the accepted lead to Replied. It uses a temporary SQLite database and a fixture score; it never fetches listings, calls an LLM, sends Telegram messages, or touches your CRM database.

For a separate check of live listing collection, run the tests and then try the no-LLM command in a **fresh copy** with no credentials. That command still fetches public listings and writes to local SQLite, but does not send Telegram notifications or call a model.

```bash
python -m pip install -r requirements.txt pytest
python -m pytest -q
python scripts/main.py --once --dry-run --max-llm 0
```

## Quick Start

```bash
cp .env.example .env
# Fill TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, and OPENROUTER_API_KEY (or GEMINI/OPENAI)
pip install -r requirements.txt

# Run unit tests
pytest -v

# Dry-run with optional scoring: no Telegram messages, but may use API quota and writes to SQLite
python scripts/main.py --once --dry-run --max-llm 5

# Run continuous collector + interactive Telegram CRM bot
python scripts/main.py
```

### Docker Deployment
```bash
docker compose up -d --build
```
