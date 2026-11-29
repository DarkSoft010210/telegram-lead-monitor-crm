"""Optional passive Telethon collector strictly for login-required TG groups."""

from __future__ import annotations

import asyncio
import logging
import random
from typing import Any

from config import Settings
from models import RawLead

from .telegram_web import extract_budget_hint, extract_title_line

logger = logging.getLogger(__name__)


async def _fetch_telethon_async(
    sources: list[dict[str, Any]],
    settings: Settings,
) -> list[RawLead]:
    try:
        from telethon import TelegramClient  # type: ignore[import-not-found]
        from telethon.errors import FloodWaitError, RPCError  # type: ignore[import-not-found]
    except ImportError:
        logger.info("Telethon package not installed; skipping telethon sources")
        return []

    api_id = int(settings.telegram_api_id)
    session_path = str(settings.data_dir / settings.telegram_session_name)
    leads: list[RawLead] = []

    client = TelegramClient(session_path, api_id, settings.telegram_api_hash)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            logger.warning(
                "Telethon session is not authorized yet; skipping passive group reads"
            )
            return []

        for idx, src in enumerate(sources):
            if idx > 0:
                await asyncio.sleep(random.uniform(1.0, 2.2))

            url = str(src["url"]).rstrip("/")
            handle = url.rsplit("/", 1)[-1].lstrip("@")
            src_id = str(src["id"])
            try:
                # Passive read-only get_messages; NEVER auto-join or send messages.
                entity = await client.get_entity(handle)
                messages = await client.get_messages(entity, limit=20)
                for msg in messages:
                    text = (msg.message or "").strip()
                    if not text:
                        continue
                    msg_url = f"https://t.me/{handle}/{msg.id}"
                    pub = msg.date.isoformat() if msg.date else ""
                    leads.append(
                        RawLead(
                            source_id=src_id,
                            source_name=str(src["name"]),
                            platform="telegram",
                            language=str(src.get("language", "ru")),
                            url=msg_url,
                            title=extract_title_line(text),
                            text=text,
                            budget_raw=extract_budget_hint(text),
                            published_at=pub,
                        )
                    )
            except FloodWaitError as exc:
                logger.warning("Telethon FloodWait (%ss) on %s; skipping", exc.seconds, src_id)
            except (RPCError, ValueError) as exc:
                logger.warning("Telethon read skipped for %s: %s", src_id, exc)
    finally:
        await client.disconnect()

    return leads


def collect_telegram_telethon(
    sources: list[dict[str, Any]],
    settings: Settings,
) -> list[RawLead]:
    """Run passive Telethon collector only if API_ID & API_HASH are configured."""
    if not settings.telegram_api_id or not settings.telegram_api_hash:
        logger.debug(
            "TELEGRAM_API_ID/HASH not set; skipping %d telethon sources",
            len(sources),
        )
        return []

    if not settings.telegram_api_id.isdigit():
        logger.warning("TELEGRAM_API_ID must be numeric; skipping telethon sources")
        return []

    try:
        return asyncio.run(_fetch_telethon_async(sources, settings))
    except Exception as exc:
        logger.warning("Telethon collector skipped due to error: %s", exc)
        return []
