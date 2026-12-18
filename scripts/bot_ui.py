"""Interactive Telegram Bot CRM for browsing leads, tracking statuses, and urgency."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from config import Settings
from notifier import (
    STATUS_LABELS,
    URGENCY_LABELS,
    VIEW_LABELS,
    answer_callback_query,
    build_main_reply_keyboard,
    edit_telegram_html,
    format_lead_row,
    get_telegram_updates,
    send_telegram_html,
)
from storage import LeadStorage, RevisionConflict

logger = logging.getLogger("bot_ui")

_MENU_TEXT_TO_VIEW: dict[str, str] = {
    "📥 Новые заявки": "inbox",
    "🔥 Горящие": "hot",
    "📩 Откликнулся": "replied",
    "🛠 В работе": "in_progress",
    "✅ Завершённые": "done",
    "⏭ Отложенные": "skipped",
}

_SCRAPE_LOCK = threading.Lock()


def _trigger_async_scrape(settings: Settings) -> None:
    """Run one live scrape pass in a background thread when the user taps '🔄 Спарсить сейчас'."""
    if not _SCRAPE_LOCK.acquire(blocking=False):
        send_telegram_html(
            settings,
            "⏳ Парсер уже работает — дождитесь завершения текущего прогона.",
            reply_markup=build_main_reply_keyboard(),
        )
        return

    send_telegram_html(
        settings,
        "🔄 Запускаю сбор свежих заказов... Как закончу (~30–60 сек), пришлю итог и новые заявки.",
        reply_markup=build_main_reply_keyboard(),
    )

    def _worker() -> None:
        try:
            from main import run_pass

            summary = run_pass(settings, dry_run=False, max_llm=settings.max_llm_calls_per_run)
            report = "\n".join(
                [
                    "✅ <b>Прогон парсера завершён!</b>",
                    f"🔎 Собрано постов: <b>{summary['collected_raw']}</b> (новых: <b>{summary['new_unique']}</b>)",
                    f"🧹 Прошли фильтр: <b>{summary['stage1_passed']}</b> | Оценено LLM: <b>{summary['llm_scored']}</b>",
                    f"🔥 Подошли (≥{summary['score_threshold']}): <b>{summary['qualified_high_score']}</b> | Отправлено: <b>{summary['notified']}</b>",
                    "",
                    "Нажмите <b>📥 Новые заявки</b>, чтобы листать все доступные заказы.",
                ]
            )
            send_telegram_html(settings, report, reply_markup=build_main_reply_keyboard())
        except Exception as exc:
            logger.error("On-demand scrape failed: %s", exc)
            try:
                send_telegram_html(
                    settings,
                    "⚠️ Не удалось завершить прогон парсера (подробности в логе ПК).",
                    reply_markup=build_main_reply_keyboard(),
                )
            except Exception:
                pass
        finally:
            _SCRAPE_LOCK.release()

    threading.Thread(target=_worker, daemon=True, name="on-demand-scrape").start()


def format_stats_message(storage: LeadStorage, min_score: int) -> str:
    """Build compact HTML summary of CRM buckets and urgency counts."""
    c = storage.get_crm_counts(min_score=min_score)
    replied_rows = storage.list_leads_by_view("replied", min_score=min_score)
    work_rows = storage.list_leads_by_view("in_progress", min_score=min_score)
    replied_hot = sum(1 for r in replied_rows if r.get("urgency") == "hot")
    work_hot = sum(1 for r in work_rows if r.get("urgency") == "hot")

    return "\n".join(
        [
            "📊 <b>Сводка по вашим заявкам:</b>",
            "",
            f"📥 Новые (непросмотренные): <b>{c['inbox']}</b>",
            f"🔥 Горящие (всего активных): <b>{c['hot']}</b>",
            f"📩 Откликнулся: <b>{c['replied']}</b> (из них 🔥 горит: <b>{replied_hot}</b>, ⏳ подождёт: <b>{c['replied'] - replied_hot}</b>)",
            f"🛠 В работе: <b>{c['in_progress']}</b> (из них 🔥 горит: <b>{work_hot}</b>, ⏳ подождёт: <b>{c['in_progress'] - work_hot}</b>)",
            f"✅ Завершённые: <b>{c['done']}</b>",
            f"⏭ Отложенные — <b>{c['skipped']}</b>",
            "",
            "Нажимайте кнопки меню внизу, чтобы листать списки, а кнопки под карточкой — чтобы менять статус и срочность.",
        ]
    )


def send_bot_menu(settings: Settings, storage: LeadStorage) -> dict[str, Any]:
    """Send welcome summary with persistent reply keyboard menu."""
    text = format_stats_message(storage, min_score=settings.lead_score_threshold)
    return send_telegram_html(settings, text, reply_markup=build_main_reply_keyboard())


def _render_view_message(
    storage: LeadStorage,
    settings: Settings,
    view: str,
    index: int = 0,
) -> tuple[str, dict[str, Any] | None]:
    leads = storage.list_leads_by_view(view, min_score=settings.lead_score_threshold)
    view_title = VIEW_LABELS.get(view, "Заявки")
    if not leads:
        empty_hint = (
            "Все заявки разобраны. Дождитесь следующего обновления или верните заявку из отложенных."
            if view == "inbox"
            else "Здесь пока пусто."
        )
        return f"📂 <b>{view_title}</b>\n\n{empty_hint}", None

    safe_idx = index % len(leads)
    row = leads[safe_idx]
    return format_lead_row(row, view=view, index=safe_idx, total=len(leads))


def handle_update(settings: Settings, storage: LeadStorage, update: dict[str, Any]) -> None:
    """Process one Telegram message or callback_query strictly for the authorized owner chat."""
    allowed_chat = str(settings.telegram_chat_id).strip()

    if "message" in update:
        msg = update["message"]
        chat_id = str((msg.get("chat") or {}).get("id", ""))
        if not allowed_chat or chat_id != allowed_chat or (msg.get("chat") or {}).get("type") != "private":
            logger.warning("Ignored Telegram message outside the owner's private chat")
            return

        text = str(msg.get("text") or "").strip()
        if text in {"/start", "/menu", "📊 Статистика"}:
            send_bot_menu(settings, storage)
            return

        if text == "🔄 Спарсить сейчас":
            _trigger_async_scrape(settings)
            return

        view = _MENU_TEXT_TO_VIEW.get(text)
        if view:
            html_text, markup = _render_view_message(storage, settings, view, index=0)
            send_telegram_html(
                settings,
                html_text,
                reply_markup=markup if markup is not None else build_main_reply_keyboard(),
            )
            return

        send_telegram_html(
            settings,
            "Используйте кнопки меню внизу для просмотра заявок или введите /menu.",
            reply_markup=build_main_reply_keyboard(),
        )
        return

    if "callback_query" in update:
        cq = update["callback_query"]
        cq_id = str(cq.get("id") or "")
        msg = cq.get("message") or {}
        chat_id = str((msg.get("chat") or {}).get("id", ""))
        if (not allowed_chat or chat_id != allowed_chat or (msg.get("chat") or {}).get("type") != "private"
                or str((cq.get("from") or {}).get("id", "")) != allowed_chat):
            logger.warning("Ignored Telegram callback outside the owner's private chat")
            return
        if not isinstance(msg.get("message_id"), int) or msg["message_id"] <= 0:
            return
        message_id = msg["message_id"]

        data = str(cq.get("data") or "")
        if data == "noop":
            answer_callback_query(settings, cq_id)
            return

        parts = data.split(":")
        cmd = parts[0]

        if cmd == "nav" and len(parts) == 3:
            view = parts[1]
            try:
                idx = int(parts[2])
            except ValueError:
                idx = 0
            html_text, markup = _render_view_message(storage, settings, view, index=idx)
            if message_id:
                edit_telegram_html(settings, message_id, html_text, reply_markup=markup)
            answer_callback_query(settings, cq_id)
            return

        if cmd == "history" and len(parts) == 2:
            try:
                lead_id = int(parts[1])
            except ValueError:
                answer_callback_query(settings, cq_id, "Некорректный ID заявки")
                return
            row = storage.get_lead_by_id(lead_id) if 0 < lead_id < 2**63 else None
            if not row:
                answer_callback_query(settings, cq_id, "Заявка не найдена")
                return
            lines = [f"<b>История заявки №{lead_id}</b> · UTC"]
            for entry in storage.history(lead_id, 10):
                labels = STATUS_LABELS if entry["field"] == "user_status" else URGENCY_LABELS
                before = labels.get(entry["previous"], "—")
                after = labels.get(entry["current"], "—")
                stamp = entry["changed_at"][:16].replace("T", " ")
                lines.append(f"{stamp}  {before} → {after}")
            if len(lines) == 1:
                lines.append("Изменений пока нет.")
            answer_callback_query(settings, cq_id)
            send_telegram_html(settings, "\n".join(lines))
            return

        if cmd in {"urg", "act"}:
            if len(parts) != 5:
                answer_callback_query(settings, cq_id, "Откройте свежую карточку через меню")
                return
            view = parts[3]
            try:
                lead_id = int(parts[2])
                revision = int(parts[4])
                if not 0 < lead_id < 2**63 or view not in {*VIEW_LABELS, "skipped", "alert"}:
                    raise ValueError
                change = storage.set_user_status if cmd == "act" else storage.set_urgency
                ok = change(lead_id, parts[1], expected=revision)
            except RevisionConflict:
                answer_callback_query(settings, cq_id, "Заявка уже изменилась. Откройте её заново.")
                return
            except ValueError:
                answer_callback_query(settings, cq_id, "Некорректное действие")
                return
            if not ok:
                answer_callback_query(settings, cq_id, "Заявка не найдена")
                return

        if cmd == "act":
            new_status = parts[1]
            label = STATUS_LABELS.get(new_status, new_status)
            toast = (
                "Заявка перенесена в отложенные"
                if new_status == "skipped"
                else f"Статус: {label}"
            )
            answer_callback_query(settings, cq_id, toast)

            if not message_id:
                return

            if view == "alert":
                row = storage.get_lead_by_id(lead_id)
                if row:
                    html_text, markup = format_lead_row(row, view="alert", index=0, total=1)
                    edit_telegram_html(settings, message_id, html_text, reply_markup=markup)
            else:
                # Immediately show next remaining lead in this CRM list (zero repeats!)
                html_text, markup = _render_view_message(storage, settings, view, index=0)
                edit_telegram_html(settings, message_id, html_text, reply_markup=markup)
            return

        if cmd == "urg":
            new_urgency = parts[1]
            label = URGENCY_LABELS.get(new_urgency, new_urgency)
            answer_callback_query(settings, cq_id, f"Срочность: {label}")

            if not message_id:
                return

            if view == "alert":
                row = storage.get_lead_by_id(lead_id)
                if row:
                    html_text, markup = format_lead_row(row, view="alert", index=0, total=1)
                    edit_telegram_html(settings, message_id, html_text, reply_markup=markup)
            else:
                leads = storage.list_leads_by_view(view, min_score=settings.lead_score_threshold)
                target_idx = next((i for i, r in enumerate(leads) if int(r["id"]) == lead_id), 0)
                html_text, markup = _render_view_message(storage, settings, view, index=target_idx)
                edit_telegram_html(settings, message_id, html_text, reply_markup=markup)
            return

        answer_callback_query(settings, cq_id)


def run_bot_loop(
    settings: Settings,
    stop_event: threading.Event,
    *,
    send_startup_menu: bool = False,
) -> None:
    """Run Telegram long-polling loop until stop_event is set."""
    storage = LeadStorage(settings.db_path)
    try:
        if send_startup_menu:
            try:
                send_bot_menu(settings, storage)
            except Exception as exc:
                logger.warning("Could not send startup bot menu: %s", exc)

        saved_offset = storage.get_bot_state("last_update_id", "")
        offset: int | None = int(saved_offset) + 1 if saved_offset.isdigit() else None
        logger.info("Interactive Telegram bot CRM started (offset=%s)", offset)

        while not stop_event.is_set():
            try:
                updates = get_telegram_updates(settings, offset=offset, timeout=20)
                for upd in updates:
                    upd_id = int(upd.get("update_id", 0))
                    try:
                        handle_update(settings, storage, upd)
                    except Exception as exc:
                        logger.error("Error handling Telegram update %d: %s", upd_id, exc)
                    offset = upd_id + 1
                    storage.set_bot_state("last_update_id", str(upd_id))
            except Exception as exc:
                if not stop_event.is_set():
                    logger.warning("Telegram getUpdates transient error: %s", exc)
                    time.sleep(3.0)
    finally:
        storage.close()
        logger.info("Interactive Telegram bot CRM stopped.")
