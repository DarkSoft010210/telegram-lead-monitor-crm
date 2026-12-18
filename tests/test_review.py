from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import sqlite3
from types import SimpleNamespace

import pytest

import bot_ui
import demo_crm_offline
from models import RawLead, ScoredLead
from notifier import format_lead_row
from review_demo import SAMPLE, ingest, preview
from storage import LeadStorage, RevisionConflict


@pytest.fixture
def database(tmp_path):
    with closing(LeadStorage(tmp_path / "test.db")) as db:
        ingest(db, json.loads(SAMPLE.read_text(encoding="utf-8")))
        yield db


def test_listing_demo_preserves_offline_filter_and_status_flow(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    demo_crm_offline.main()
    output = capsys.readouterr().out
    assert "1 accepted, 2 duplicates (URL and text), 1 vacancy filtered" in output
    assert "Inbox 1 -> 0; Replied 0 -> 1; Hot 0" in output
    assert not list(tmp_path.iterdir())


def test_browser_sample_is_reproducible_without_network_or_accounts():
    found = preview()
    assert found == json.loads((SAMPLE.parent / "inbox.json").read_text(encoding="utf-8"))
    assert [row["result"] for row in found["initial"]][-2:] == ["same_text", "same_url"]
    assert sum(row["result"] == "created" for row in found["replay"]) == 0
    assert len(found["cards"]) == 6 and found["counts"]["hot"] == 2
    assert found["counts"]["inbox"] == 4 and [row["id"] for row in found["cards"][:4]] == [1, 5, 3, 2]


def test_atomic_status_replay_and_history(database):
    assert database.set_user_status(1, "done", expected=0)
    assert database.set_user_status(1, "done", expected=1)
    assert database.set_urgency(1, "normal", expected=1)
    assert database.get_lead_by_id(1)["revision"] == 2
    assert [row["current"] for row in database.history(1)] == ["normal", "done"]
    assert not database.history(33)
    assert not database.set_user_status(33, "done")
    assert len(database.history(1, limit=1)) == 1
    assert database.get_crm_counts()["hot"] == 1


def test_stale_callback_cannot_undo_newer_decision(database):
    assert database.set_user_status(1, "in_progress", expected=0)
    with pytest.raises(RevisionConflict):
        database.set_user_status(1, "skipped", expected=0)
    assert database.get_lead_by_id(1)["user_status"] == "in_progress"
    assert len(database.history(1)) == 1


@pytest.mark.parametrize("bad", [-1, True, 1.5])
def test_bad_expected_revision(database, bad):
    with pytest.raises(ValueError):
        database.set_user_status(1, "in_progress", expected=bad)
    assert not database.history(1)


def test_failed_history_insert_rolls_back_status(database):
    with database._conn:
        database._conn.execute(
            "CREATE TRIGGER reject_event BEFORE INSERT ON lead_history BEGIN SELECT RAISE(ABORT,'no event'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="no event"):
        database.set_user_status(1, "done")
    row = database.get_lead_by_id(1)
    assert row["user_status"] == "inbox" and row["revision"] == 0 and not database.history(1)


def test_migration_preserves_existing_status_and_row_ids(database, tmp_path):
    assert database.set_user_status(2, "replied")
    with database._conn:
        database._conn.execute("DROP TABLE lead_history")
        database._conn.execute("ALTER TABLE leads DROP COLUMN revision")
    with closing(LeadStorage(tmp_path / "test.db")) as migrated:
        row = migrated.get_lead_by_id(2)
        assert row["user_status"] == "replied" and row["revision"] == 0
        assert migrated.set_user_status(2, "done", expected=0)
        assert migrated.history(2)[0]["previous"] == "replied"


def test_repeated_scoring_preserves_manually_lowered_priority(database):
    assert database.set_urgency(1, "normal")
    prior = database.get_lead_by_id(1)
    raw = RawLead("demo", "Форма", "demo", "ru", prior["url"], prior["title"], prior["text"])
    database.update_scored(1, ScoredLead(raw, 8, "catalogue", "", "", "", "", "test", ""))
    assert database.get_lead_by_id(1)["urgency"] == "normal"


def test_parallel_review_has_one_winner(database, tmp_path):
    def save(status):
        with closing(LeadStorage(tmp_path / "test.db")) as conn:
            try:
                return conn.set_user_status(3, status, expected=0)
            except RevisionConflict:
                return False

    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(save, ["in_progress", "skipped", "replied", "done"] * 2))
    assert results.count(True) == 1
    assert len(database.history(3)) == 1


@pytest.fixture
def adapter(monkeypatch, database):
    calls = []
    for name in ("answer_callback_query", "edit_telegram_html", "send_telegram_html"):

        def remember(*args, method=name, **kwargs):
            calls.append((method, args[1:], kwargs))

        monkeypatch.setattr(bot_ui, name, remember)

    def simulate(data, chat=77, sender=77, chat_type="private"):
        calls.clear()
        update = {
            "callback_query": {
                "id": "test",
                "from": {"id": sender},
                "data": data,
                "message": {"chat": {"id": chat, "type": chat_type}, "message_id": 41},
            }
        }
        settings = SimpleNamespace(telegram_chat_id="77", lead_score_threshold=7)
        bot_ui.handle_update(settings, database, update)
        return calls

    return simulate


def test_real_telegram_handlers_on_stub_transport(adapter, database):
    body, keys = format_lead_row(database.get_lead_by_id(1), view="inbox", total=6)
    assert body
    actions = [item["callback_data"] for row in keys["inline_keyboard"] for item in row if "callback_data" in item]
    assert all(len(data.encode("utf-8")) <= 64 for data in actions)
    token = next(action for action in actions if action.startswith("act:in_progress:"))
    assert [call[0] for call in adapter(token)] == ["answer_callback_query", "edit_telegram_html"]
    assert database.get_lead_by_id(1)["user_status"] == "in_progress"
    assert "уже изменилась" in adapter(token)[0][1][-1]
    result = adapter("history:1")
    assert result[-1][0] == "send_telegram_html" and "В работе" in result[-1][1][0]
    assert "История заявки" in result[-1][1][0] and len(database.history(1)) == 1


@pytest.mark.parametrize("kwargs", [{"chat": 78}, {"sender": 78}, {"chat_type": "group"}])
def test_callbacks_only_in_private_owner_chat(adapter, database, kwargs):
    assert not adapter("act:skipped:1:inbox:0", **kwargs)
    assert database.get_lead_by_id(1)["user_status"] == "inbox" and not database.history(1)


def test_snoozed_lead_can_be_found_and_restored_from_menu(adapter, database):
    adapter("act:skipped:1:inbox:0")
    assert database.get_crm_counts()["skipped"] == 1
    settings = SimpleNamespace(lead_score_threshold=7)
    _, markup = bot_ui._render_view_message(database, settings, "skipped")
    assert bot_ui._MENU_TEXT_TO_VIEW["⏭ Отложенные"] == "skipped"
    token = next(
        item["callback_data"]
        for row in markup["inline_keyboard"]
        for item in row
        if item.get("callback_data", "").startswith("act:inbox:")
    )
    adapter(token)
    assert database.get_crm_counts()["skipped"] == 0
    assert [row["current"] for row in database.history(1)] == ["inbox", "skipped"]


@pytest.mark.parametrize(
    "value",
    [
        "act:done:1:inbox",
        "act:unknown:1:inbox:0",
        "urg:hot:1234:alert:0",
        "urg:hot:1:mystery:0",
        "act:skipped:x:alert:0",
        "history:0",
    ],
)
def test_stale_legacy_or_malformed_buttons_do_not_change_cards(adapter, database, value):
    result = adapter(value)
    assert len(result) == 1 and result[0][0] == "answer_callback_query"
    assert not database.history(1)
