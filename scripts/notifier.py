"""Telegram Bot API HTML notifier, inline CRM keyboards, and secret-safe transport."""

from __future__ import annotations

import html
import logging
import re
from typing import Any

import httpx

from config import Settings
from models import RawLead, ScoredLead

logger = logging.getLogger(__name__)

_TELEGRAM_MAX_LEN = 4096

_IGNORED_TG_HANDLES = frozenset(
    {
        "digitaltender",
        "webfrl",
        "chooseajob",
        "laborxweb3jobs",
        "itfreelancers",
        "zakazy_it",
        "zakazy_freelance",
        "workayte",
        "job_python",
        "jc_it",
        "vakansii_it",
        "normrabota",
        "theyseeku",
        "remoteit",
        "remoteweb3jobs",
        "web3hiring",
        "cryptojobslist",
        "s",
        "joinchat",
    }
)

_TG_CONTACT_RE = re.compile(
    r"(?:https?://t\.me/|(?<![\w.])@)([A-Za-z][A-Za-z0-9_]{3,31})(?!\w)",
    re.IGNORECASE,
)


def extract_client_contact(text: str, source_url: str = "") -> tuple[str, str] | None:
    """Extract a direct client Telegram @username + t.me URL from lead text (skipping channels & bots)."""
    if not text:
        return None
    source_channel = ""
    if "t.me/" in source_url.lower():
        parts = [p for p in source_url.split("?")[0].rstrip("/").split("/") if p]
        for idx, p in enumerate(parts):
            if p.lower() == "t.me" and idx + 1 < len(parts):
                cand = parts[idx + 1]
                if cand.lower() == "s" and idx + 2 < len(parts):
                    cand = parts[idx + 2]
                source_channel = cand.lower()
                break

    for m in _TG_CONTACT_RE.finditer(text):
        handle = m.group(1)
        low = handle.lower()
        if low in _IGNORED_TG_HANDLES or low == source_channel:
            continue
        if low.endswith("bot"):
            continue
        return f"@{handle}", f"https://t.me/{handle}"
    return None

STATUS_LABELS: dict[str, str] = {
    "inbox": "📥 Новая",
    "replied": "📩 Откликнулся",
    "in_progress": "🛠 В работе",
    "done": "✅ Завершена",
    "skipped": "⏭ Пропущена",
}

URGENCY_LABELS: dict[str, str] = {
    "hot": "🔥 Горит",
    "normal": "⏳ Подождёт",
}

VIEW_LABELS: dict[str, str] = {
    "inbox": "📥 Новые заявки",
    "replied": "📩 Откликнулся",
    "in_progress": "🛠 В работе",
    "hot": "🔥 Горящие",
    "done": "✅ Завершённые",
    "skipped": "⏭ Отложенные",
}


def _sanitize_error(exc: Exception, token: str) -> str:
    msg = str(exc)
    if token:
        msg = msg.replace(token, "***")
    return msg


def build_main_reply_keyboard() -> dict[str, Any]:
    """Persistent bottom menu buttons for browsing and managing leads in Telegram."""
    return {
        "keyboard": [
            [{"text": "📥 Новые заявки"}, {"text": "🔄 Спарсить сейчас"}],
            [{"text": "📩 Откликнулся"}, {"text": "🛠 В работе"}],
            [{"text": "🔥 Горящие"}, {"text": "✅ Завершённые"}],
            [{"text": "⏭ Отложенные"}, {"text": "📊 Статистика"}],
        ],
        "resize_keyboard": True,
        "is_persistent": True,
    }


def build_lead_inline_keyboard(
    lead_id: int,
    url: str,
    *,
    user_status: str = "inbox",
    urgency: str = "normal",
    view: str = "alert",
    index: int = 0,
    total: int = 1,
    contact_url: str = "",
    revision: int = 0,
) -> dict[str, Any]:
    """Build inline CRM action, urgency, pagination, and direct contact buttons for a lead card."""
    rows: list[list[dict[str, str]]] = []

    # Row 1: workflow status actions
    action_row: list[dict[str, str]] = []
    if user_status != "replied":
        action_row.append({"text": "📩 Откликнулся", "callback_data": f"act:replied:{lead_id}:{view}"})
    if user_status != "in_progress":
        action_row.append({"text": "🛠 В работе", "callback_data": f"act:in_progress:{lead_id}:{view}"})
    if user_status != "skipped":
        action_row.append({"text": "⏭ Отложить", "callback_data": f"act:skipped:{lead_id}:{view}"})
    if action_row:
        rows.append(action_row)

    # Row 2: urgency toggle + complete / restore
    urg_row: list[dict[str, str]] = []
    if urgency == "hot":
        urg_row.append({"text": "⏳ Подождёт", "callback_data": f"urg:normal:{lead_id}:{view}"})
    else:
        urg_row.append({"text": "🔥 Горит", "callback_data": f"urg:hot:{lead_id}:{view}"})

    if user_status != "done":
        urg_row.append({"text": "✅ Готово", "callback_data": f"act:done:{lead_id}:{view}"})
    if user_status != "inbox":
        urg_row.append({"text": "📥 В новые", "callback_data": f"act:inbox:{lead_id}:{view}"})
    rows.append(urg_row)

    # Row 3: pagination when browsing a CRM list with >1 item
    if view != "alert" and total > 1:
        prev_idx = (index - 1) % total
        next_idx = (index + 1) % total
        rows.append(
            [
                {"text": "⬅️ Пред.", "callback_data": f"nav:{view}:{prev_idx}"},
                {"text": f"{index + 1}/{total}", "callback_data": "noop"},
                {"text": "След. ➡️", "callback_data": f"nav:{view}:{next_idx}"},
            ]
        )

    # Row 4: direct links (original post + direct client DM button if detected)
    link_row: list[dict[str, str]] = []
    clean_url = (url or "").strip()
    if clean_url.startswith(("http://", "https://")):
        link_row.append({"text": "🌐 Открыть оригинал", "url": clean_url})
    clean_contact = (contact_url or "").strip()
    if clean_contact.startswith(("http://", "https://")):
        link_row.append({"text": "💬 Написать клиенту", "url": clean_contact})
    if link_row:
        rows.append(link_row)

    for row in rows:
        for item in row:
            data = item.get("callback_data", "")
            if data.startswith(("act:", "urg:")):
                token = f"{data}:{revision}"
                if len(token.encode("utf-8")) > 64:
                    raise ValueError("Callback exceeds Telegram's 64-byte limit")
                item["callback_data"] = token
    rows.append([{"text": "История изменений", "callback_data": f"history:{lead_id}"}])
    return {"inline_keyboard": rows}


def row_to_scored_lead(row: dict[str, Any]) -> ScoredLead:
    """Reconstruct a ScoredLead object from a SQLite leads row dictionary."""
    raw = RawLead(
        source_id=str(row.get("source_id") or ""),
        source_name=str(row.get("source_name") or ""),
        platform=str(row.get("platform") or ""),
        language=str(row.get("language") or "ru"),
        url=str(row.get("url") or ""),
        title=str(row.get("title") or ""),
        text=str(row.get("text") or ""),
        budget_raw=str(row.get("budget_raw") or ""),
        published_at=str(row.get("published_at") or ""),
        url_hash=str(row.get("url_hash") or ""),
        text_fingerprint=str(row.get("text_fingerprint") or ""),
    )
    return ScoredLead(
        raw=raw,
        score=int(row.get("score") or 0),
        category=str(row.get("category") or "Other"),
        benchmark_category=str(row.get("benchmark_category") or ""),
        client_budget=str(row.get("client_budget") or "Не указан"),
        our_baseline=str(row.get("our_baseline") or ""),
        quoted_price=str(row.get("quoted_price") or ""),
        reason=str(row.get("reason") or ""),
        pitch_draft=str(row.get("pitch_draft") or ""),
        llm_model=str(row.get("llm_model") or ""),
    )


def format_lead_message(
    scored: ScoredLead,
    *,
    is_test: bool = False,
    user_status: str = "inbox",
    urgency: str = "normal",
    header_tag: str = "",
) -> str:
    """Format a scored lead as clean HTML for Telegram sendMessage / editMessageText."""
    lead = scored.raw
    badge = "🔥" if scored.score >= 8 else "✅"
    prefix = "🧪 <b>[TEST]</b> " if is_test else ""

    source_esc = html.escape(lead.source_name)
    url_esc = html.escape(lead.url, quote=True)
    title_esc = html.escape(lead.title[:160])
    raw_body = (lead.text or lead.title or "").strip()
    if len(raw_body) > 1200:
        raw_body = raw_body[:1197].rstrip() + "..."
    body_esc = html.escape(raw_body)
    cat_esc = html.escape(scored.category)
    lang_esc = html.escape(lead.language.upper())
    client_budget_esc = html.escape(scored.client_budget)
    baseline_esc = html.escape(scored.our_baseline)
    quoted_esc = html.escape(scored.quoted_price)
    reason_esc = html.escape(scored.reason)
    pitch_esc = html.escape(scored.pitch_draft)
    status_label = STATUS_LABELS.get(user_status, STATUS_LABELS["inbox"])
    urgency_label = URGENCY_LABELS.get(urgency, URGENCY_LABELS["normal"])
    contact = extract_client_contact(lead.text, lead.url)

    lines: list[str] = []
    if header_tag:
        lines.append(f"📂 <b>{html.escape(header_tag)}</b>")
    lines.extend(
        [
            f"{prefix}{badge} <b>Оценка: {scored.score}/10</b> | <code>#{cat_esc}</code> | <b>{lang_esc}</b>",
            f"📍 <b>Статус:</b> {status_label} | <b>Срочность:</b> {urgency_label}",
            f"📌 <b>{title_esc}</b>",
            f"🔗 <b>Источник:</b> {source_esc}",
            f"🌐 <b>Ссылка на сообщение:</b> <a href=\"{url_esc}\">{url_esc}</a>",
        ]
    )
    if contact:
        handle_esc = html.escape(contact[0])
        contact_url_esc = html.escape(contact[1], quote=True)
        lines.append(f"👤 <b>Контакт клиента:</b> <a href=\"{contact_url_esc}\">{handle_esc}</a>")
    lines.extend(
        [
            f"💰 Бюджет клиента: <code>{client_budget_esc}</code> | Наш минимум: <code>{baseline_esc}</code>",
            f"🏷 <b>Предлагаемая цена: {quoted_esc}</b>",
            f"📝 {reason_esc}",
            "",
            "💬 <b>Что написал клиент:</b>",
            f"<blockquote>{body_esc}</blockquote>",
            "",
            "✉️ <b>Черновик отклика (нажмите, чтобы скопировать):</b>",
            f"<pre>{pitch_esc}</pre>",
        ]
    )
    text = "\n".join(lines)
    if len(text) > _TELEGRAM_MAX_LEN:
        overflow = len(text) - _TELEGRAM_MAX_LEN + 20
        quote_idx = len(lines) - 4
        if len(raw_body) > 250:
            trim_body = min(overflow, len(raw_body) - 250)
            body_esc = html.escape(raw_body[: len(raw_body) - trim_body].rstrip() + "...")
            lines[quote_idx] = f"<blockquote>{body_esc}</blockquote>"
            text = "\n".join(lines)
        if len(text) > _TELEGRAM_MAX_LEN:
            overflow = len(text) - _TELEGRAM_MAX_LEN + 20
            trimmed_pitch = (
                html.escape(scored.pitch_draft[: max(100, len(scored.pitch_draft) - overflow)]) + "..."
            )
            lines[-1] = f"<pre>{trimmed_pitch}</pre>"
            text = "\n".join(lines)
    return text


def format_lead_row(
    row: dict[str, Any],
    *,
    view: str = "inbox",
    index: int = 0,
    total: int = 1,
) -> tuple[str, dict[str, Any]]:
    """Format a DB lead row + its matching inline CRM keyboard."""
    scored = row_to_scored_lead(row)
    user_status = str(row.get("user_status") or "inbox")
    urgency = str(row.get("urgency") or "normal")
    lead_id = int(row["id"])
    view_title = VIEW_LABELS.get(view, "Заявки")
    header_tag = f"{view_title} ({index + 1}/{total})" if view != "alert" else ""

    text = format_lead_message(
        scored,
        is_test=False,
        user_status=user_status,
        urgency=urgency,
        header_tag=header_tag,
    )
    contact = extract_client_contact(scored.raw.text, scored.raw.url)
    markup = build_lead_inline_keyboard(
        lead_id=lead_id,
        url=scored.raw.url,
        user_status=user_status,
        urgency=urgency,
        view=view,
        index=index,
        total=total,
        contact_url=contact[1] if contact else "",
        revision=int(row.get("revision") or 0),
    )
    return text, markup


def _call_telegram_api(
    settings: Settings,
    method: str,
    payload: dict[str, Any],
    *,
    timeout_s: float = 15.0,
) -> dict[str, Any]:
    token = settings.telegram_bot_token
    if not token:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN in .env")

    endpoint = f"https://api.telegram.org/bot{token}/{method}"
    try:
        with httpx.Client(timeout=httpx.Timeout(timeout_s)) as client:
            resp = client.post(endpoint, json=payload)
            resp.raise_for_status()
            data = resp.json()
            if not data.get("ok"):
                raise RuntimeError(f"Telegram API {method} ok=false: {data.get('description')}")
            return data
    except Exception as exc:
        safe_msg = _sanitize_error(exc, token)
        raise RuntimeError(f"Telegram {method} failed: {safe_msg}") from None


def send_telegram_html(
    settings: Settings,
    html_text: str,
    *,
    reply_markup: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Send an HTML message via Telegram Bot API and verify ok=true."""
    if not settings.telegram_chat_id:
        raise RuntimeError("Missing TELEGRAM_CHAT_ID in .env")
    payload: dict[str, Any] = {
        "chat_id": settings.telegram_chat_id,
        "text": html_text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    return _call_telegram_api(settings, "sendMessage", payload)


def edit_telegram_html(
    settings: Settings,
    message_id: int,
    html_text: str,
    *,
    reply_markup: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Edit an existing Telegram HTML message in place (ignores unchanged-content errors)."""
    if not settings.telegram_chat_id:
        raise RuntimeError("Missing TELEGRAM_CHAT_ID in .env")
    payload: dict[str, Any] = {
        "chat_id": settings.telegram_chat_id,
        "message_id": message_id,
        "text": html_text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    try:
        return _call_telegram_api(settings, "editMessageText", payload)
    except RuntimeError as exc:
        if "message is not modified" in str(exc).lower():
            return {"ok": True, "not_modified": True}
        raise


def answer_callback_query(
    settings: Settings,
    callback_query_id: str,
    text: str = "",
) -> dict[str, Any]:
    """Acknowledge a Telegram inline button click with an optional short toast."""
    payload: dict[str, Any] = {"callback_query_id": callback_query_id}
    if text:
        payload["text"] = text[:180]
    return _call_telegram_api(settings, "answerCallbackQuery", payload)


def get_telegram_updates(
    settings: Settings,
    *,
    offset: int | None = None,
    timeout: int = 25,
) -> list[dict[str, Any]]:
    """Long-poll Telegram getUpdates for interactive buttons and menu commands."""
    payload: dict[str, Any] = {
        "timeout": timeout,
        "allowed_updates": ["message", "callback_query"],
    }
    if offset is not None:
        payload["offset"] = offset
    data = _call_telegram_api(settings, "getUpdates", payload, timeout_s=float(timeout + 10))
    return list(data.get("result") or [])


def send_lead_notification(
    settings: Settings,
    scored: ScoredLead,
    *,
    lead_id: int | None = None,
    urgency: str = "normal",
) -> dict[str, Any]:
    """Send a scored lead alert with interactive CRM buttons attached."""
    msg = format_lead_message(scored, is_test=False, user_status="inbox", urgency=urgency)
    contact = extract_client_contact(scored.raw.text, scored.raw.url)
    markup = (
        build_lead_inline_keyboard(
            lead_id=lead_id,
            url=scored.raw.url,
            user_status="inbox",
            urgency=urgency,
            view="alert",
            contact_url=contact[1] if contact else "",
        )
        if lead_id is not None
        else None
    )
    return send_telegram_html(settings, msg, reply_markup=markup)


def send_test_notification(settings: Settings) -> dict[str, Any]:
    """Send 1 formatted test lead card to verify Telegram Bot delivery."""
    sample_raw = RawLead(
        source_id="test_smoke",
        source_name="Workoverall Pipeline Check",
        platform="telegram",
        language="ru",
        url="https://t.me/digitaltender/12345",
        title="Telegram-бот для приёма заявок + интеграция Google Sheets (Smoke Test)",
        text=(
            "Всем привет! Нужен Telegram-бот для приёма заявок от клиентов с сохранением в Google Sheets "
            "и уведомлением менеджера. Бюджет 12 000 ₽, сроки до 3–4 дней. Пишите в ЛС."
        ),
        budget_raw="12 000 ₽",
        published_at="2026-11-28",
    )
    sample_scored = ScoredLead(
        raw=sample_raw,
        score=9,
        category="Bot",
        benchmark_category="bots",
        client_budget="12 000 ₽",
        our_baseline="3 000 ₽ (~$40)",
        quoted_price="12 000 ₽",
        reason="Golden Rule verified: client budget (12 000 ₽) > floor (3 000 ₽), quoted verbatim.",
        pitch_draft=(
            "Привет! Увидел задачу по Telegram-боту с выгрузкой в Google Sheets.\n"
            "Сделаю на Python (aiogram) + Google Sheets API, передам код в Git и помогу запустить на VPS.\n"
            "В ваш бюджет 12 000 ₽ уложусь, ориентир по срокам — 3 дня. Официально как Самозанятый (чек, МИР/СБП).\n"
            "Подскажите, нужны ли админ-уведомления и деплой на ваш сервер?"
        ),
        llm_model=settings.openrouter_model,
    )
    msg = format_lead_message(sample_scored, is_test=True, user_status="inbox", urgency="normal")
    return send_telegram_html(settings, msg, reply_markup=build_main_reply_keyboard())
