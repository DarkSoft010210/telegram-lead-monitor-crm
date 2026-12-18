"""Replay reviewed support tickets in a disposable local CRM without collecting or sending messages."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import unicodedata
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from storage import LeadStorage, compute_url_hash

SAMPLE = Path(__file__).resolve().parents[1] / "docs" / "parcel-ticket.json"
FIELDS = {"schema", "request_id", "language", "reason", "handbook", "summary"}
REASONS = {
    "individual": "Индивидуальный случай",
    "unknown": "Нет ответа в справочнике",
    "multiple": "Несколько тем",
    "ambiguous": "Нужно уточнение",
}
LIMIT = 4096
ID = re.compile(r"[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}")
CONTACT = re.compile(r"@|(?:[0-9][ ().+-]*){5,}|https?:|www\.|(?:^|\s)t\.me/", re.IGNORECASE)


def parse_ticket(payload: bytes) -> dict[str, str]:
    if len(payload) > LIMIT:
        raise ValueError("Ticket exceeds 4096 bytes")
    try:
        data = json.loads(payload.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        raise ValueError("Expected UTF-8 JSON") from None
    if not isinstance(data, dict) or set(data) != FIELDS or not all(isinstance(v, str) for v in data.values()):
        raise ValueError("Expected the six Parcel ticket fields")
    if (
        data["schema"] != "parcel.ticket.v1" or not ID.fullmatch(data["request_id"])
        or data["language"] not in {"ru", "en"} or data["reason"] not in REASONS
        or not re.fullmatch(r"[0-9]{4}\.(?:0[1-9]|1[0-2])", data["handbook"])
    ):
        raise ValueError("Invalid ticket metadata")
    summary = data["summary"]
    canonical = unicodedata.normalize("NFKC", summary)
    if (
        not 8 <= len(summary) <= 240 or " ".join(summary.split()) != summary
        or CONTACT.search(canonical)
        or any(unicodedata.category(char) in {"Cc", "Cf", "Cs"} for char in canonical)
    ):
        raise ValueError("Invalid summary. Use a short fictional note without personal details.")
    return data


class TicketDemo(LeadStorage):
    """Reuse the local CRM's revision and history handling with a stable support request key."""

    def receive(self, payload: bytes) -> tuple[str, int]:
        ticket = parse_ticket(payload)
        uid = ticket["request_id"]
        url = f"https://example.test/parcel/{uid}"
        key = compute_url_hash(url)
        signature = hashlib.sha256(json.dumps(ticket, sort_keys=True).encode()).hexdigest()
        note, lang = ticket["summary"], ticket["language"]
        title = note if len(note) <= 67 else note[:64] + "…"
        with self._conn as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT id, text_fingerprint FROM leads WHERE url_hash=?", (key,)).fetchone()
            if prior is not None:
                return ("repeat" if prior["text_fingerprint"] == signature else "conflict", prior["id"])
            if db.execute("SELECT COUNT(*) FROM leads WHERE source_id='parcel-demo'").fetchone()[0] >= 30:
                raise ValueError("This example accepts at most 30 distinct tickets")
            # A zero sort weight keeps these fixtures outside the live collector's default views.
            row = db.execute(
                """INSERT INTO leads(
                       url_hash,text_fingerprint,source_id,source_name,platform,language,url,title,text,
                       status,score,category,reason,created_at
                    ) VALUES(?,?,'parcel-demo',?,'demo',?,?,?,?,'scored',0,?,?,?)""",
                (key, signature, "Поддержка · " + lang.upper(), lang, url, title, note,
                 REASONS[ticket["reason"]], ticket["handbook"], datetime.now(timezone.utc).isoformat()),
            )
            return ("new", row.lastrowid)


def run(files: list[Path]) -> None:
    with TemporaryDirectory() as work, closing(TicketDemo(Path(work) / "inbox.db")) as db:
        for index, file in enumerate(files, start=1):
            with file.open("rb") as stream:
                payload = stream.read(LIMIT + 1)
            outcome, number = db.receive(payload)
            if outcome == "new":
                db.set_user_status(number, "in_progress", expected=0)
            again, existing = db.receive(payload)
            record = db.get_lead_by_id(existing)
            print(f"File {index}. Card {number}. {outcome}, replay {again}, "
                  f"status {record['user_status']}, revision {record['revision']}.")
        print("Distinct tickets:", len(db.list_leads_by_view("in_progress")))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="*", type=Path, default=[SAMPLE])
    try:
        run(parser.parse_args().files)
    except (OSError, ValueError) as error:
        parser.exit(2, f"Could not process the example. {error}\n")
