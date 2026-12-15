"""Offline portfolio demo: fixture input; real filter, dedup and CRM storage."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from filter_local import filter_lead_local
from models import RawLead, ScoredLead
from storage import LeadStorage, ensure_hashes


def main() -> None:
    brief = RawLead("demo-original", "Synthetic", "fixture", "ru",
                    "https://example.invalid/orders/42", "Интеграция Telegram и CRM",
                    "Нужно перенести заявки в Google Sheets через n8n. Не срочно.")
    fixtures = [
        brief,
        replace(brief, source_id="demo-tracking",
                url=brief.url + "?utm_source=test", text=brief.text + " Бюджет согласуем."),
        replace(brief, source_id="demo-repost",
                url="https://example.invalid/reposts/77", title=brief.title.upper()),
        replace(brief, source_id="demo-job", url="https://example.invalid/jobs/10",
                title="Python-разработчик", text="Ищем в штат на постоянную работу."),
    ]
    original, tracking, repost, _ = [ensure_hashes(item) for item in fixtures]
    assert tracking.url_hash == original.url_hash
    assert tracking.text_fingerprint != original.text_fingerprint
    assert repost.url_hash != original.url_hash
    assert repost.text_fingerprint == original.text_fingerprint

    with TemporaryDirectory() as tmp:
        db = LeadStorage(Path(tmp) / "demo.sqlite")
        try:
            lead_id = None
            counts = {"accepted": 0, "duplicates": 0, "filtered": 0}
            for item in fixtures:
                if db.exists(item.url_hash, item.text_fingerprint):
                    counts["duplicates"] += 1
                    continue
                result = filter_lead_local(item)
                if not result.passed:
                    counts["filtered"] += 1
                    assert result.reason.startswith("fulltime_or_hr:")
                    continue
                lead_id = db.insert_lead(item, status="new", filter_reason=result.reason)
                counts["accepted"] += 1
            assert counts == {"accepted": 1, "duplicates": 2, "filtered": 1}
            assert lead_id is not None
            db.update_scored(lead_id, ScoredLead(
                raw=brief, score=8, category="automation", benchmark_category="",
                client_budget="", our_baseline="", quoted_price="",
                reason="Synthetic score; no LLM called", pitch_draft="", llm_model="fixture",
            ))
            assert [row["id"] for row in db.list_leads_by_view("inbox")] == [lead_id]
            assert not db.list_leads_by_view("hot")
            changed = db.set_user_status(lead_id, "replied")
            assert changed
            assert not db.list_leads_by_view("inbox")
            assert [row["id"] for row in db.list_leads_by_view("replied")] == [lead_id]
            print("4 fixtures: 1 accepted, 2 duplicates (URL and text), 1 vacancy filtered")
            print("Local CRM: Inbox 1 -> 0; Replied 0 -> 1; Hot 0")
            print("Score supplied by fixture; no API, model, or Telegram calls")
        finally:
            db.close()


if __name__ == "__main__":
    main()
