"""Focused unit tests for deduplication, Stage-1 filter, Golden Rule, and HTML escaping."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from collectors.telegram_web import is_laborx_html_alive
from filter_local import filter_lead_local
from models import RawLead
from notifier import (
    _sanitize_error,
    build_lead_inline_keyboard,
    build_main_reply_keyboard,
    extract_client_contact,
    format_lead_message,
    format_lead_row,
)
from scorer import _MODEL_COOLDOWN_UNTIL, _enforce_golden_rule, _order_openrouter_candidates
from storage import LeadStorage, detect_urgency


def _load_pricing() -> dict:
    with (ROOT / "config" / "pricing_benchmarks.json").open("r", encoding="utf-8") as fh:
        return json.load(fh)


def test_dual_dedup(tmp_path: Path) -> None:
    db = LeadStorage(tmp_path / "test.db")
    try:
        lead1 = RawLead(
            source_id="s1",
            source_name="S1",
            platform="telegram",
            language="ru",
            url="https://t.me/ch/1?utm_source=tg",
            title="Нужен Telegram бот",
            text="Нужен Telegram бот на Python + aiogram с оплатой.",
        )
        lead_same_url = RawLead(
            source_id="s1",
            source_name="S1",
            platform="telegram",
            language="ru",
            url="https://t.me/ch/1/",
            title="Другой заголовок",
            text="Другой текст заказа про парсер.",
        )
        lead_same_text = RawLead(
            source_id="s2",
            source_name="S2",
            platform="telegram",
            language="ru",
            url="https://t.me/other/99",
            title="Нужен Telegram бот!!",
            text="нужен   telegram  бот на python + aiogram с оплатой",
        )
        assert db.insert_lead(lead1) is not None
        assert db.insert_lead(lead_same_url) is None
        assert db.insert_lead(lead_same_text) is None
    finally:
        db.close()


def test_stage1_filter_drops_junk_and_keeps_niche() -> None:
    excluded = ["upwork.com", "fl.ru"]
    drops = [
        RawLead("t", "T", "telegram", "ru", "https://t.me/a/1", "Python dev", "Ищем в штат на оклад 5/2 в офис"),
        RawLead("t", "T", "telegram", "ru", "https://t.me/a/2", "Корректор", "Тип работы: постоянная. Выплаты через СБП."),
        RawLead("t", "T", "telegram", "ru", "https://t.me/a/3", "ИИ-креатор", "Создавать короткие ИИ-ролики для Reels"),
        RawLead("t", "T", "telegram", "en", "https://t.me/a/4", "Traffic", "Organic traffic for a Telegram game"),
        RawLead("t", "T", "telegram", "ru", "https://t.me/a/5", "Промо", "ИЩЕТЕ ВЕБ-ДИЗАЙНЕРА? Предлагаю услуги по сайтам"),
        RawLead("t", "T", "telegram", "en", "https://upwork.com/jobs/1", "Python bot", "Build a Python Telegram bot"),
    ]
    for lead in drops:
        res = filter_lead_local(lead, excluded)
        assert not res.passed, f"Expected drop for {lead.title}, got ok"

    keeps = [
        RawLead("t", "T", "telegram", "ru", "https://t.me/a/10", "Бот в TG", "Нужен Telegram-бот на aiogram + Google Sheets, бюджет 15 000 ₽"),
        RawLead("t", "T", "telegram", "en", "https://t.me/a/11", "Scraper", "Need Playwright Python scraper for e-commerce prices, budget $200"),
        RawLead("t", "T", "telegram", "en", "https://t.me/a/12", "n8n AI", "Looking for n8n + OpenAI RAG assistant integrated with CRM"),
    ]
    for lead in keeps:
        res = filter_lead_local(lead, excluded)
        assert res.passed, f"Expected pass for {lead.title}, got {res.reason}"


def test_golden_client_budget_rule() -> None:
    pricing = _load_pricing()
    lead_ru = RawLead("k", "Kwork", "kwork.ru", "ru", "https://kwork.ru/1", "Bot", "Нужен бот")
    # LLM erroneously tried to undercut client's 15 000 ₽ down to our 3 000 ₽ floor
    scored_ru = _enforce_golden_rule(
        {
            "score": 8,
            "category": "Bot",
            "benchmark_category": "bots",
            "client_budget": "15 000 ₽",
            "quoted_price": "3 000 ₽",
            "reason": "Good fit",
            "pitch_draft": "Привет!",
        },
        lead_ru,
        pricing,
    )
    assert scored_ru.quoted_price == "15 000 ₽"

    lead_en = RawLead("l", "LaborX", "telegram", "en", "https://t.me/l/1", "Bot", "Need bot")
    scored_en = _enforce_golden_rule(
        {
            "score": 9,
            "category": "Bot",
            "benchmark_category": "bots",
            "client_budget": "$250 USDT",
            "quoted_price": "$40",
            "reason": "Good fit",
            "pitch_draft": "Hey!",
        },
        lead_en,
        pricing,
    )
    assert scored_en.quoted_price == "$250 USDT"

    # Severely underpaid lead gets score penalty
    scored_low = _enforce_golden_rule(
        {
            "score": 8,
            "category": "Bot",
            "benchmark_category": "bots",
            "client_budget": "500 ₽",
            "quoted_price": "500 ₽",
            "reason": "Low pay",
            "pitch_draft": "",
        },
        lead_ru,
        pricing,
    )
    assert scored_low.score <= 4


def test_notifier_escaping_and_secret_mask() -> None:
    pricing = _load_pricing()
    lead = RawLead("t", "T <1>", "telegram", "en", "https://t.me/a/1?x=1&y=2", "Fix <bug>", "Body")
    scored = _enforce_golden_rule(
        {
            "score": 8,
            "category": "Fix",
            "benchmark_category": "web_mvp_fixes",
            "client_budget": "$100",
            "quoted_price": "$100",
            "reason": "A & B < C",
            "pitch_draft": "Use <script> safely & cleanly",
        },
        lead,
        pricing,
    )
    msg = format_lead_message(scored)
    assert "&lt;script&gt;" in msg
    assert "&amp;" in msg
    assert "https://t.me/a/1?x=1&amp;y=2" in msg
    assert "<blockquote>Body</blockquote>" in msg
    assert _sanitize_error(RuntimeError("https://api.telegram.org/botSECRET123/sendMessage"), "SECRET123") == (
        "https://api.telegram.org/bot***/sendMessage"
    )


def test_crm_statuses_urgency_and_non_repeating_inbox(tmp_path: Path) -> None:
    pricing = _load_pricing()
    db = LeadStorage(tmp_path / "crm.db")
    try:
        l1 = RawLead("s", "S", "telegram", "ru", "https://t.me/ch/101", "Срочно бот", "Нужен бот срочно сегодня!")
        l2 = RawLead("s", "S", "telegram", "ru", "https://t.me/ch/102", "Парсер", "Нужен парсер, не горит, обсудим")
        id1 = db.insert_lead(l1)
        id2 = db.insert_lead(l2)
        assert id1 is not None and id2 is not None

        s1 = _enforce_golden_rule(
            {"score": 8, "category": "Bot", "benchmark_category": "bots", "client_budget": "10 000 ₽", "quoted_price": "10 000 ₽", "reason": "ok", "pitch_draft": "hi"},
            l1,
            pricing,
        )
        s2 = _enforce_golden_rule(
            {"score": 9, "category": "Parser", "benchmark_category": "parsers", "client_budget": "15 000 ₽", "quoted_price": "15 000 ₽", "reason": "ok", "pitch_draft": "hi"},
            l2,
            pricing,
        )
        db.update_scored(id1, s1)
        db.update_scored(id2, s2)

        assert detect_urgency(l1.combined_text) == "hot"
        assert detect_urgency(l2.combined_text) == "normal"

        # Hot lead prioritized first in inbox
        inbox = db.list_leads_by_view("inbox", min_score=7)
        assert [int(r["id"]) for r in inbox] == [id1, id2]

        # Skip lead 1 -> never repeats in inbox
        assert db.set_user_status(id1, "skipped")
        assert [int(r["id"]) for r in db.list_leads_by_view("inbox", min_score=7)] == [id2]

        # Reply to lead 2 and mark it hot -> moves to replied & hot, gone from inbox
        assert db.set_user_status(id2, "replied")
        assert db.set_urgency(id2, "hot")
        assert db.list_leads_by_view("inbox", min_score=7) == []
        assert [int(r["id"]) for r in db.list_leads_by_view("replied", min_score=7)] == [id2]
        assert [int(r["id"]) for r in db.list_leads_by_view("hot", min_score=7)] == [id2]

        # Move to in_progress and toggle urgency back to normal
        assert db.set_user_status(id2, "in_progress")
        assert db.set_urgency(id2, "normal")
        assert [int(r["id"]) for r in db.list_leads_by_view("in_progress", min_score=7)] == [id2]
        assert db.list_leads_by_view("hot", min_score=7) == []

        row = db.get_lead_by_id(id2)
        assert row is not None
        html_text, kb = format_lead_row(row, view="in_progress", index=0, total=2)
        assert "🛠 В работе" in html_text
        assert "⏳ Подождёт" in html_text
        flat_cb = [btn.get("callback_data", "") for r in kb["inline_keyboard"] for btn in r]
        assert f"urg:hot:{id2}:in_progress:{row['revision']}" in flat_cb
        assert "nav:in_progress:1" in flat_cb
        assert "keyboard" in build_main_reply_keyboard()
        assert "inline_keyboard" in build_lead_inline_keyboard(id2, "https://t.me/ch/102")
    finally:
        db.close()


def test_laborx_liveness_check() -> None:
    dead_shell = "<html><head><title>Loading</title></head><body>" + ("x" * 20_000) + "</body></html>"
    live_ssr = (
        "<html><head><title>Smart contract audit - freelance job, $50</title></head><body>"
        + ("x" * 60_000)
        + "</body></html>"
    )
    assert not is_laborx_html_alive(404, live_ssr)
    assert not is_laborx_html_alive(200, dead_shell)
    assert is_laborx_html_alive(200, live_ssr)


def test_paywall_filter_contact_extraction_and_openrouter_cooldown() -> None:
    # 1. Anti-aggregator & repeating spam filter
    leadradar = RawLead("tg_zakazy_it", "Zakazy", "telegram", "ru", "https://t.me/zakazy_it/502", "Сайт", "Нужен сайт. Контакт заказчика — в LeadRadar")
    spam = RawLead("tg_zakazy_freelance", "ZF", "telegram", "ru", "https://t.me/zakazy_freelance/1", "Заказы", "Как перестать постоянно искать заказчиков? Подборка заказов в боте")
    assert not filter_lead_local(leadradar).passed
    assert not filter_lead_local(spam).passed

    # 2. Direct client contact extraction (skips channel handle and *bot handles)
    c1 = extract_client_contact("Писать менеджеру @helper_bot или @zakazy_it, прямой контакт @ivan_dev", "https://t.me/zakazy_it/505")
    assert c1 == ("@ivan_dev", "https://t.me/ivan_dev")
    c2 = extract_client_contact("Контакт: https://t.me/alice_founder (срочно)", "https://t.me/digitaltender/100")
    assert c2 == ("@alice_founder", "https://t.me/alice_founder")
    assert extract_client_contact("Только @digitaltender и @my_helper_bot", "https://t.me/digitaltender/100") is None

    # 3. OpenRouter 429 cooldown moves throttled primary to end of candidate list
    _MODEL_COOLDOWN_UNTIL.clear()
    _MODEL_COOLDOWN_UNTIL["google/gemma-4-26b-a4b-it:free"] = 1000.0
    ordered = _order_openrouter_candidates("google/gemma-4-26b-a4b-it:free", now=500.0)
    assert ordered[0] == "particle-ai/particle-1:free"
    assert ordered[-1] == "google/gemma-4-26b-a4b-it:free"
    _MODEL_COOLDOWN_UNTIL.clear()
