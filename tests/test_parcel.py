from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from threading import Barrier
from uuid import uuid4

import pytest

from parcel_demo import SAMPLE, TicketDemo, parse_ticket, run


def payload(**updates):
    return json.dumps({**json.loads(SAMPLE.read_text(encoding="utf-8")), **updates}, ensure_ascii=False).encode()


def test_stable_id_and_summary_across_operators_and_restart(tmp_path):
    file = tmp_path / "demo.db"
    with closing(TicketDemo(file)) as db:
        assert db.receive(payload()) == ("new", 1)
        assert db.set_user_status(1, "in_progress", expected=0)
        assert db.set_urgency(1, "hot", expected=1)
    with closing(TicketDemo(file)) as db:
        assert db.receive(b"\xef\xbb\xbf" + payload()) == ("repeat", 1)
        assert db.receive(payload(summary="Другая краткая запись.")) == ("conflict", 1)
        assert db.receive(payload(language="en")) == ("conflict", 1)
        row, = db.list_leads_by_view("in_progress")
        assert row["text"] == parse_ticket(payload())["summary"]
        assert row["urgency"] == "hot" and row["revision"] == 2 and len(db.history(1)) == 2
        assert db.receive(payload(request_id=str(uuid4()))) == ("new", 2)
        assert len(db.list_leads_by_view("inbox", min_score=0)) == 1


def test_parallel_delivery_creates_one_card(tmp_path):
    file = tmp_path / "cases.db"
    barrier = Barrier(6, timeout=15)
    with closing(TicketDemo(file)):
        pass

    def send(_):
        with closing(TicketDemo(file)) as db:
            barrier.wait()
            return db.receive(payload())

    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(send, range(6)))
    assert results.count(("new", 1)) == 1
    assert results.count(("repeat", 1)) == 5


def test_file_limits_and_errors_do_not_create_rows(tmp_path):
    cases = [
        b"{}", b"null", b"\xff", b"{" * 4097, payload(extra="field"), payload(language="fr"),
        payload(handbook="2026.99"), payload(request_id="bad"), payload(reason="none"),
        payload(summary="Личный номер +7 900 000 00 00"), payload(summary="Контакт buyer@example.test"),
        payload(summary="Скрытый\u200b знак"), payload(summary="Х" * 241), payload(summary="Один\nдва"),
    ]
    with closing(TicketDemo(tmp_path / "demo.db")) as db:
        for case in cases:
            with pytest.raises(ValueError):
                db.receive(case)
        assert db.list_leads_by_view("inbox", min_score=0) == []
        assert db.receive(payload()) == ("new", 1)
        for _ in range(29):
            assert db.receive(payload(request_id=str(uuid4())))[0] == "new"
        with pytest.raises(ValueError, match="30"):
            db.receive(payload(request_id=str(uuid4())))
        assert db.receive(payload()) == ("repeat", 1)


def test_cli_exercise_prints_results_without_original_text(capsys):
    run([SAMPLE, SAMPLE])
    report = capsys.readouterr().out
    assert "Distinct tickets: 1" in report and "status in_progress, revision 1" in report
    assert "Коробка" not in report and "743861d4" not in report
