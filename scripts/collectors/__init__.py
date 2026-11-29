"""Multi-source lead collectors package."""

from __future__ import annotations

import logging
from typing import Any

from config import Settings
from models import RawLead

from .boards import collect_board_sources
from .telegram_telethon import collect_telegram_telethon
from .telegram_web import collect_telegram_web

logger = logging.getLogger(__name__)


def collect_all_leads(settings: Settings) -> tuple[list[RawLead], dict[str, int]]:
    """Run all enabled collectors safely and return (leads, per_group_counts)."""
    enabled = settings.enabled_sources
    tg_web_sources = [
        s for s in enabled if s.get("scraping_method") == "web_preview"
    ]
    tg_telethon_sources = [
        s for s in enabled if s.get("scraping_method") == "telethon"
    ]
    board_sources = [
        s
        for s in enabled
        if s.get("scraping_method") in ("rss", "html", "reddit_json")
    ]

    all_leads: list[RawLead] = []
    stats: dict[str, int] = {
        "telegram_web": 0,
        "telegram_telethon": 0,
        "boards": 0,
    }

    for group_name, fn, group_sources in (
        ("telegram_web", collect_telegram_web, tg_web_sources),
        ("telegram_telethon", collect_telegram_telethon, tg_telethon_sources),
        ("boards", collect_board_sources, board_sources),
    ):
        if not group_sources:
            continue
        try:
            items = fn(group_sources, settings)
            all_leads.extend(items)
            stats[group_name] = len(items)
        except Exception as exc:  # pragma: no cover - defensive boundary
            logger.error("Collector group %s failed unexpectedly: %s", group_name, exc)

    return all_leads, stats


def summarize_source_counts(sources: list[dict[str, Any]]) -> dict[str, int]:
    """Count enabled sources grouped by scraping_method."""
    counts: dict[str, int] = {}
    for src in sources:
        method = str(src.get("scraping_method", "unknown"))
        counts[method] = counts.get(method, 0) + 1
    return counts
