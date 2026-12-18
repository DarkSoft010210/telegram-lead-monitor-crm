"""Replay a fixed, fictional inbox in a temporary SQLite database. No .env, Telegram, web or LLM calls."""

import argparse
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from models import RawLead, ScoredLead
from storage import LeadStorage, compute_url_hash

SAMPLE = Path(__file__).resolve().parents[1] / "docs" / "sample.json"


def ingest(store: LeadStorage, items: list[dict]) -> list[dict]:
    decisions = []
    for item in items:
        lead = RawLead(
            source_id="demo",
            source_name=item["source"],
            platform="demo",
            language="ru",
            url="https://example.test/" + item["key"],
            title=item["title"],
            text=item["text"],
        )
        existing_url = store.exists(compute_url_hash(lead.url), "")
        row_id = store.insert_lead(lead)
        if row_id is not None:
            scored = ScoredLead(
                raw=lead,
                score=item["score"],
                category=item["topic"],
                benchmark_category="",
                client_budget="",
                our_baseline="",
                quoted_price="",
                reason="Учебный пример. Категорию и порядок задали вручную.",
                pitch_draft="",
                llm_model="fixture",
            )
            store.update_scored(row_id, scored)
        decisions.append(
            {
                "source": item["source"],
                "title": item["title"],
                "result": "created" if row_id is not None else "same_url" if existing_url else "same_text",
            }
        )
    return decisions


def preview():
    with TemporaryDirectory() as work, closing(LeadStorage(Path(work) / "demo.db")) as db:
        items = json.loads(SAMPLE.read_text(encoding="utf-8"))
        initial = ingest(db, items)
        rows = db.list_leads_by_view("inbox")
        by_title = {row["title"]: row["id"] for row in rows}
        db.set_user_status(by_title[items[3]["title"]], "in_progress", expected=0)
        db.set_user_status(by_title[items[5]["title"]], "done", expected=0)
        replay = ingest(db, items)
        cards = []
        for view in ("inbox", "in_progress", "done"):
            for row in db.list_leads_by_view(view):
                card = {
                    field: row[field]
                    for field in (
                        "id",
                        "title",
                        "text",
                        "category",
                        "source_name",
                        "score",
                        "user_status",
                        "urgency",
                        "revision",
                    )
                }
                card["history"] = [
                    {field: event[field] for field in ("field", "previous", "current", "revision")}
                    for event in reversed(db.history(row["id"]))
                ]
                cards.append(card)
        return {"cards": cards, "initial": initial, "replay": replay, "counts": db.get_crm_counts()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="Export synthetic data to a new JSON file")
    args = parser.parse_args()
    report = preview()
    if args.out:
        try:
            with args.out.open("x", encoding="utf-8") as file:
                json.dump(report, file, ensure_ascii=False, indent=2)
                file.write("\n")
        except OSError as error:
            parser.exit(1, f"Could not export. {error}\n")
    print(f"{len(report['initial'])} events, {len(report['cards'])} cards")
    print("New on replay:", sum(item["result"] == "created" for item in report["replay"]))
    print("Views:", report["counts"])


if __name__ == "__main__":
    main()
