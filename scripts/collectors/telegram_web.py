"""Public Telegram web preview collector (t.me/s/<channel>, anti-ban polite jitter)."""

from __future__ import annotations

import logging
import random
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from bs4 import BeautifulSoup

from config import Settings
from models import RawLead

logger = logging.getLogger(__name__)

_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
}

_BUDGET_HINT_RE = re.compile(
    r"(?:бюджет|оплата|стоимость|цена|budget|rate|pay|reward)\s*[:\-–—]?\s*"
    r"([^\n.;]{2,40}?(?:₽|руб\.?|usd|usdt|usdc|eth|bnb|\$|€|/hr|/hour))|"
    r"((?:\$\s?\d[\d\s,.]{0,12}(?:\s?[-–]\s?\$?\d[\d\s,.]{0,12})?)|"
    r"(?:\d[\d\s,.]{2,12}\s?(?:₽|руб\.?|usdt|usd)))",
    re.IGNORECASE,
)


def extract_title_line(body: str) -> str:
    """Pick the first meaningful line containing letters/digits (skip emoji-only headers)."""
    lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
    for idx, ln in enumerate(lines):
        if re.search(r"[0-9A-Za-zА-Яа-яЁё]{2,}", ln):
            if ln.endswith(":") and idx + 1 < len(lines):
                return f"{ln} {lines[idx + 1]}"[:140]
            return ln[:140]
    return lines[0][:140] if lines else ""


def extract_budget_hint(text: str) -> str:
    """Extract a concise budget string from post text if present."""
    if not text:
        return ""
    m = _BUDGET_HINT_RE.search(text)
    if not m:
        return ""
    val = (m.group(1) or m.group(2) or "").strip()
    return re.sub(r"\s+", " ", val)[:60]


def _is_within_freshness(published_at: str, max_days: int) -> bool:
    if not published_at:
        return True
    try:
        dt = datetime.fromisoformat(published_at.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        cutoff = datetime.now(timezone.utc) - timedelta(days=max_days)
        return dt >= cutoff
    except ValueError:
        return True


_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)


def is_laborx_html_alive(status_code: int, html_text: str) -> bool:
    """Detect whether a LaborX /jobs/ page is live (SSR hydrated) vs deleted (SPA 404 shell)."""
    if status_code != 200 or not html_text:
        return False
    m = _TITLE_RE.search(html_text[:3000])
    title = re.sub(r"\s+", " ", m.group(1)).strip().lower() if m else ""
    if not title or title == "loading" or "404" in title or "not found" in title:
        return False
    # Live LaborX job pages render full SSR markup (~400KB+); deleted/closed jobs render a ~20KB shell
    if len(html_text) < 40_000:
        return False
    return True


def _extract_laborx_url(wrap: Any) -> str:
    """Extract canonical https://laborx.com/... link from a Telegram message if present."""
    for a in wrap.select("a[href]"):
        href = str(a.get("href") or "").strip()
        if "laborx.com/" in href.lower():
            return href.split("?", 1)[0].rstrip("/")
    return ""


def _parse_channel_html(
    html: str,
    source: dict[str, Any],
    freshness_days: int,
    client: httpx.Client | None = None,
) -> list[RawLead]:
    soup = BeautifulSoup(html, "lxml")
    wraps = soup.select(".tgme_widget_message_wrap")
    leads: list[RawLead] = []
    source_id = str(source["id"])
    source_name = str(source["name"])
    language = str(source.get("language", "ru"))
    base_url = str(source["url"]).rstrip("/")

    for wrap in wraps:
        msg_el = wrap.select_one(".tgme_widget_message")
        text_el = wrap.select_one(".tgme_widget_message_text")
        if not text_el:
            continue

        body = text_el.get_text("\n", strip=True)
        if not body:
            continue

        # Append link preview context if present and concise
        preview_title = wrap.select_one(".link_preview_title")
        if preview_title:
            pt = preview_title.get_text(" ", strip=True)
            if pt and pt not in body:
                body = f"{body}\n{pt}"

        date_link = wrap.select_one(".tgme_widget_message_date")
        post_url = date_link.get("href", "").strip() if date_link else ""
        if not post_url and msg_el and msg_el.get("data-post"):
            post_url = f"https://t.me/{msg_el['data-post']}"
        if not post_url:
            post_url = base_url

        time_el = wrap.select_one("time")
        published_at = str(time_el.get("datetime", "")).strip() if time_el else ""
        if not _is_within_freshness(published_at, freshness_days):
            continue

        # LaborX posts in @LaborXWeb3Jobs: drop full-time /vacancies/ and deleted 404 /jobs/
        laborx_url = _extract_laborx_url(wrap)
        if laborx_url:
            if "/vacancies/" in laborx_url.lower():
                logger.debug("Skipping LaborX full-time vacancy: %s", laborx_url)
                continue
            if "/jobs/" in laborx_url.lower() and client is not None:
                try:
                    lx_resp = client.get(laborx_url)
                    if not is_laborx_html_alive(lx_resp.status_code, lx_resp.text):
                        logger.info("Skipping dead/404 LaborX job: %s", laborx_url)
                        continue
                except httpx.HTTPError as exc:
                    logger.warning("LaborX liveness check error for %s: %s", laborx_url, exc)
                    continue
                if post_url and post_url != laborx_url:
                    body = f"{body}\nTelegram post: {post_url}"
                post_url = laborx_url

        title = extract_title_line(body)
        budget_raw = extract_budget_hint(body)

        leads.append(
            RawLead(
                source_id=source_id,
                source_name=source_name,
                platform="telegram",
                language=language,
                url=post_url,
                title=title,
                text=body,
                budget_raw=budget_raw,
                published_at=published_at,
            )
        )

    return leads


def collect_telegram_web(
    sources: list[dict[str, Any]],
    settings: Settings,
) -> list[RawLead]:
    """Scrape public t.me/s/<channel> pages with polite 0.4-1.0s random jitter."""
    collected: list[RawLead] = []
    freshness_days = settings.freshness_window_days

    with httpx.Client(
        headers=_BROWSER_HEADERS,
        timeout=httpx.Timeout(15.0),
        follow_redirects=True,
    ) as client:
        for idx, src in enumerate(sources):
            if idx > 0:
                time.sleep(random.uniform(0.4, 1.0))

            url = str(src["url"])
            src_id = str(src["id"])
            try:
                resp = client.get(url)
                if resp.status_code != 200:
                    logger.warning(
                        "Telegram web preview %s returned HTTP %s; skipping",
                        src_id,
                        resp.status_code,
                    )
                    continue
                items = _parse_channel_html(resp.text, src, freshness_days, client=client)
                collected.extend(items)
                logger.debug("Collected %d posts from %s", len(items), src_id)
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning("Telegram web preview %s error: %s", src_id, exc)
            except Exception as exc:
                logger.warning("Telegram web preview %s parse failure: %s", src_id, exc)

    logger.info(
        "Telegram web preview collected %d raw posts across %d channels",
        len(collected),
        len(sources),
    )
    return collected
