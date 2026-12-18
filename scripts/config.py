"""Configuration loader and safe logging setup for the lead pipeline."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT_DIR / "config"
DATA_DIR = ROOT_DIR / "data"

SUPPORTED_LLM_PROVIDERS = ("openrouter", "gemini", "openai")


@dataclass(slots=True)
class Settings:
    """Runtime settings loaded from .env and config/*.json."""

    root_dir: Path
    data_dir: Path
    db_path: Path
    sources_config: dict[str, Any]
    pricing_benchmarks: dict[str, Any]
    llm_provider: str
    openrouter_api_key: str
    openrouter_model: str
    openrouter_base_url: str
    gemini_api_key: str
    gemini_model: str
    openai_api_key: str
    openai_model: str
    telegram_bot_token: str
    telegram_chat_id: str
    telegram_api_id: str
    telegram_api_hash: str
    telegram_session_name: str
    lead_score_threshold: int
    poll_interval_seconds: int
    max_llm_calls_per_run: int
    log_level: str

    @property
    def enabled_sources(self) -> list[dict[str, Any]]:
        """Return only sources marked enabled=True in sources_config.json."""
        return [
            src
            for src in self.sources_config.get("sources", [])
            if src.get("enabled") is True
        ]

    @property
    def excluded_platforms(self) -> list[str]:
        """Return platform domains/handles prohibited by constraints."""
        meta = self.sources_config.get("metadata", {})
        return list(meta.get("excluded_platforms_enforced", []))

    @property
    def freshness_window_days(self) -> int:
        """Return configured lead freshness window in days."""
        meta = self.sources_config.get("metadata", {})
        return int(meta.get("freshness_window_days", 14))


def _parse_int(value: str | None, default: int) -> int:
    try:
        return int(value) if value and value.strip() else default
    except ValueError:
        return default


def _load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def setup_logging(level_name: str = "INFO") -> None:
    """Configure concise logging and silence noisy HTTP libraries that may log URLs."""
    level = getattr(logging, level_name.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%H:%M:%S",
    )
    # Prevent httpx/httpcore from logging full request URLs containing bot tokens or API keys.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("telethon").setLevel(logging.WARNING)


def load_settings() -> Settings:
    """Load environment variables (without exposing secrets) and JSON configs."""
    load_dotenv(ROOT_DIR / ".env", override=False)

    sources_config = _load_json(CONFIG_DIR / "sources_config.json")
    pricing_benchmarks = _load_json(CONFIG_DIR / "pricing_benchmarks.json")

    provider = os.getenv("LLM_PROVIDER", "openrouter").strip().lower()
    if provider not in SUPPORTED_LLM_PROVIDERS:
        provider = "openrouter"

    DATA_DIR.mkdir(parents=True, exist_ok=True)

    return Settings(
        root_dir=ROOT_DIR,
        data_dir=DATA_DIR,
        db_path=DATA_DIR / "leads.db",
        sources_config=sources_config,
        pricing_benchmarks=pricing_benchmarks,
        llm_provider=provider,
        openrouter_api_key=os.getenv("OPENROUTER_API_KEY", "").strip(),
        openrouter_model=os.getenv(
            "OPENROUTER_MODEL", "google/gemma-4-26b-a4b-it:free"
        ).strip(),
        openrouter_base_url=os.getenv(
            "OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"
        )
        .strip()
        .rstrip("/"),
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip(),
        openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
        openai_model=os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip(),
        telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
        telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", "").strip(),
        telegram_api_id=os.getenv("TELEGRAM_API_ID", "").strip(),
        telegram_api_hash=os.getenv("TELEGRAM_API_HASH", "").strip(),
        telegram_session_name=os.getenv("TELEGRAM_SESSION_NAME", "lead_monitor").strip(),
        lead_score_threshold=_parse_int(os.getenv("LEAD_SCORE_THRESHOLD"), 7),
        poll_interval_seconds=_parse_int(os.getenv("POLL_INTERVAL_SECONDS"), 300),
        max_llm_calls_per_run=_parse_int(os.getenv("MAX_LLM_CALLS_PER_RUN"), 15),
        log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper(),
    )
