"""Collectors for freelance boards (RSS, HTML/JSON state) and Reddit JSON."""

from __future__ import annotations

import json
import logging
import random
import re
import time
import xml.etree.ElementTree as ET
from typing import Any
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from config import Settings
from models import RawLead

from .telegram_web import extract_budget_hint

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

_REDDIT_HEADERS = {
    "User-Agent": "FreelanceLeadMonitor/1.0 (read-only personal aggregator)",
    "Accept": "application/json",
}


def _clean_html_text(raw_html: str) -> str:
    if not raw_html:
        return ""
    if "<" not in raw_html:
        return re.sub(r"\s+", " ", raw_html).strip()
    return BeautifulSoup(raw_html, "lxml").get_text("\n", strip=True)


def _extract_balanced_json_after(text: str, marker: str) -> dict[str, Any] | None:
    idx = text.find(marker)
    if idx == -1:
        return None
    brace_start = text.find("{", idx)
    if brace_start == -1:
        return None

    depth = 0
    in_str = False
    esc = False
    limit = min(len(text), brace_start + 300_000)
    for pos in range(brace_start, limit):
        ch = text[pos]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[brace_start : pos + 1])
                    except json.JSONDecodeError:
                        return None
    return None


def _parse_rss_feed(xml_text: str, source: dict[str, Any]) -> list[RawLead]:
    root = ET.fromstring(xml_text)
    items = root.findall("./channel/item")
    leads: list[RawLead] = []
    for item in items:
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        desc_raw = item.findtext("description") or ""
        desc = _clean_html_text(desc_raw)
        pub_date = (item.findtext("pubDate") or "").strip()
        category = (item.findtext("category") or "").strip()

        full_text = f"[{category}] {desc}" if category else desc
        if not link or not (title or full_text):
            continue

        leads.append(
            RawLead(
                source_id=str(source["id"]),
                source_name=str(source["name"]),
                platform=str(source["platform"]),
                language=str(source.get("language", "ru")),
                url=link,
                title=title,
                text=full_text,
                budget_raw=extract_budget_hint(f"{title}\n{full_text}"),
                published_at=pub_date,
            )
        )
    return leads


def _parse_freelancejob_html(html: str, source: dict[str, Any]) -> list[RawLead]:
    soup = BeautifulSoup(html, "lxml")
    cards = soup.select("div.x17")
    leads: list[RawLead] = []
    base = "https://www.freelancejob.ru"

    for card in cards:
        title_link = card.select_one('a.big[href*="/vacancy/"]') or card.select_one(
            'a[href*="/vacancy/"]'
        )
        if not title_link:
            continue
        href = str(title_link.get("href", "")).strip()
        title = title_link.get_text(" ", strip=True)
        url = urljoin(base, href)

        # Description is typically in the second direct div inside div.x17
        direct_divs = card.find_all("div", recursive=False)
        desc = ""
        if len(direct_divs) >= 2:
            desc = direct_divs[1].get_text(" ", strip=True)

        budget_el = card.select_one("div.x18")
        budget_raw = budget_el.get_text(" ", strip=True) if budget_el else ""
        if "договор" in budget_raw.lower():
            budget_raw = "Договорная"

        meta_el = card.select_one("div.x20")
        published_at = meta_el.get_text(" ", strip=True) if meta_el else ""

        leads.append(
            RawLead(
                source_id=str(source["id"]),
                source_name=str(source["name"]),
                platform=str(source["platform"]),
                language=str(source.get("language", "ru")),
                url=url,
                title=title,
                text=desc or title,
                budget_raw=budget_raw,
                published_at=published_at,
            )
        )
    return leads


def _parse_kwork_html(html: str, source: dict[str, Any]) -> list[RawLead]:
    data = _extract_balanced_json_after(html, '"wantsListData"')
    if not data:
        data = _extract_balanced_json_after(html, "wantsListData")

    leads: list[RawLead] = []
    if data:
        rows = data.get("pagination", {}).get("data", [])
        for row in rows:
            proj_id = row.get("id")
            title = str(row.get("name") or "").strip()
            desc = _clean_html_text(str(row.get("description") or ""))
            if not proj_id or not (title or desc):
                continue

            price = row.get("priceLimit") or row.get("possiblePriceLimit")
            budget_raw = ""
            if price:
                try:
                    num = int(float(price))
                    if num > 0:
                        budget_raw = f"{num} ₽"
                except (ValueError, TypeError):
                    budget_raw = str(price)

            pub = str(row.get("date_create") or "")
            url = f"https://kwork.ru/projects/{proj_id}/view"
            leads.append(
                RawLead(
                    source_id=str(source["id"]),
                    source_name=str(source["name"]),
                    platform=str(source["platform"]),
                    language=str(source.get("language", "ru")),
                    url=url,
                    title=title,
                    text=desc or title,
                    budget_raw=budget_raw,
                    published_at=pub,
                )
            )
        return leads

    # Fallback HTML selector if embedded JSON layout changes
    soup = BeautifulSoup(html, "lxml")
    for card in soup.select(".want-card"):
        a = card.select_one(".wants-card__header-title a")
        if not a:
            continue
        href = str(a.get("href", "")).strip()
        title = a.get_text(" ", strip=True)
        desc_el = card.select_one(".wants-card__description-text")
        price_el = card.select_one(".wants-card__header-price")
        leads.append(
            RawLead(
                source_id=str(source["id"]),
                source_name=str(source["name"]),
                platform=str(source["platform"]),
                language=str(source.get("language", "ru")),
                url=urljoin("https://kwork.ru", href),
                title=title,
                text=desc_el.get_text(" ", strip=True) if desc_el else title,
                budget_raw=price_el.get_text(" ", strip=True) if price_el else "",
                published_at="",
            )
        )
    return leads


def _parse_laborx_html(html: str, source: dict[str, Any]) -> list[RawLead]:
    data = _extract_balanced_json_after(html, "window.__DATA__=")
    if not data:
        return []
    jobs = (
        data.get("state", {})
        .get("jobs", {})
        .get("list", {})
        .get("data", [])
    )
    leads: list[RawLead] = []
    for job in jobs:
        if not isinstance(job, dict):
            continue
        slug = job.get("slug") or job.get("id")
        title = str(job.get("title") or "").strip()
        desc = _clean_html_text(str(job.get("description") or ""))
        if not slug or not title:
            continue
        budget = str(job.get("price") or job.get("budget") or "").strip()
        leads.append(
            RawLead(
                source_id=str(source["id"]),
                source_name=str(source["name"]),
                platform="laborx.com",
                language="en",
                url=f"https://laborx.com/jobs/{slug}",
                title=title,
                text=desc or title,
                budget_raw=budget,
                published_at=str(job.get("createdAt") or ""),
            )
        )
    return leads


def _parse_reddit_json(payload: dict[str, Any], source: dict[str, Any]) -> list[RawLead]:
    children = payload.get("data", {}).get("children", [])
    leads: list[RawLead] = []
    for child in children:
        post = child.get("data", {})
        if not isinstance(post, dict) or post.get("stickied"):
            continue
        title = str(post.get("title") or "").strip()
        selftext = str(post.get("selftext") or "").strip()
        permalink = str(post.get("permalink") or "").strip()
        if not title or not permalink:
            continue
        url = urljoin("https://www.reddit.com", permalink)
        leads.append(
            RawLead(
                source_id=str(source["id"]),
                source_name=str(source["name"]),
                platform="reddit",
                language=str(source.get("language", "en")),
                url=url,
                title=title,
                text=selftext or title,
                budget_raw=extract_budget_hint(f"{title}\n{selftext}"),
                published_at=str(post.get("created_utc") or ""),
            )
        )
    return leads


def collect_board_sources(
    sources: list[dict[str, Any]],
    settings: Settings,
) -> list[RawLead]:
    """Collect leads from enabled RSS, HTML boards, and Reddit JSON endpoints."""
    del settings  # reserved for future auth/proxy settings
    collected: list[RawLead] = []
    consecutive_reddit_blocks = 0

    with httpx.Client(
        headers=_BROWSER_HEADERS,
        timeout=httpx.Timeout(18.0),
        follow_redirects=True,
    ) as client:
        for idx, src in enumerate(sources):
            method = str(src.get("scraping_method", ""))
            src_id = str(src["id"])
            platform = str(src.get("platform", ""))
            url = str(src["url"])

            if method == "reddit_json" and consecutive_reddit_blocks >= 3:
                continue

            if idx > 0:
                time.sleep(random.uniform(0.35, 0.8))

            try:
                if method == "reddit_json":
                    resp = client.get(url, headers=_REDDIT_HEADERS)
                    if resp.status_code in (403, 429):
                        consecutive_reddit_blocks += 1
                        logger.warning(
                            "Reddit %s returned HTTP %s (anonymous rate-limit/OAuth required); skipping gracefully",
                            src_id,
                            resp.status_code,
                        )
                        if consecutive_reddit_blocks == 3:
                            logger.warning(
                                "Reddit returned HTTP 403/429 across 3 subreddits; skipping remaining reddit_json sources this pass"
                            )
                        continue
                    resp.raise_for_status()
                    consecutive_reddit_blocks = 0
                    items = _parse_reddit_json(resp.json(), src)
                else:
                    resp = client.get(url)
                    if resp.status_code != 200:
                        logger.warning(
                            "Board %s returned HTTP %s; skipping",
                            src_id,
                            resp.status_code,
                        )
                        continue
                    if method == "rss":
                        items = _parse_rss_feed(resp.text, src)
                    elif "freelancejob.ru" in platform:
                        items = _parse_freelancejob_html(resp.text, src)
                    elif "kwork.ru" in platform:
                        items = _parse_kwork_html(resp.text, src)
                    elif "laborx.com" in platform:
                        items = _parse_laborx_html(resp.text, src)
                        if not items:
                            logger.info(
                                "LaborX web SPA returned no SSR jobs (live feed covered by @LaborXWeb3Jobs)"
                            )
                    else:
                        items = []

                collected.extend(items)
                logger.info("Board %s collected %d leads", src_id, len(items))
            except (httpx.HTTPError, ET.ParseError, json.JSONDecodeError, ValueError) as exc:
                logger.warning("Board %s error: %s", src_id, exc)
            except Exception as exc:
                logger.warning("Board %s unexpected parse error: %s", src_id, exc)

    return collected
