"""SQLite lead storage with dual SHA-256 deduplication (URL + text fingerprint)."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from models import RawLead, ScoredLead

_DROP_QUERY_PARAMS = frozenset(
    {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "ref", "fbclid"}
)

VALID_USER_STATUSES = frozenset({"inbox", "replied", "in_progress", "done", "skipped"})
VALID_URGENCIES = frozenset({"hot", "normal"})

_NOT_URGENT_RE = re.compile(
    r"(?:не\s+(?:срочн|горит|горящ)|не\s+к\s+спеху|без\s+спешки|\bnot\s+urgent\b|\bno\s+rush\b)",
    re.IGNORECASE,
)

_URGENT_RE = re.compile(
    r"(?:"
    r"срочн|горит|горящ|сегодня|прямо сейчас|в ближайш(?:ие|ее) (?:часы|время|дни)|"
    r"нужно вчера|до конца дня|как можно скорее|"
    r"\basap\b|\burgent(?:ly)?\b|\btoday\b|\bimmediately\b|\brush\b|\bhot\b"
    r")",
    re.IGNORECASE,
)


def detect_urgency(text: str) -> str:
    """Infer initial urgency ('hot' vs 'normal') from client post text."""
    if not text:
        return "normal"
    cleaned = _NOT_URGENT_RE.sub(" ", text)
    if _URGENT_RE.search(cleaned):
        return "hot"
    return "normal"


def canonicalize_url(url: str) -> str:
    """Normalize URL by stripping tracking params and trailing slash noise."""
    raw = url.strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    scheme = parsed.scheme.lower() or "https"
    netloc = parsed.netloc.lower()
    path = parsed.path.rstrip("/") or "/"
    query_items = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in _DROP_QUERY_PARAMS
    ]
    query = urlencode(sorted(query_items))
    return urlunparse((scheme, netloc, path, "", query, ""))


def compute_url_hash(url: str) -> str:
    """Compute SHA-256 hex digest of canonicalized URL or message identifier."""
    canonical = canonicalize_url(url)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def compute_text_fingerprint(text: str) -> str:
    """Compute SHA-256 hex digest of normalized lowercase alphanumeric text."""
    alnum = re.sub(r"[^0-9a-zа-яё]+", "", text.lower(), flags=re.UNICODE)
    if not alnum:
        alnum = text.strip().lower()
    return hashlib.sha256(alnum.encode("utf-8")).hexdigest()


def ensure_hashes(lead: RawLead) -> RawLead:
    """Populate url_hash and text_fingerprint on a RawLead if missing."""
    if not lead.url_hash:
        seed = lead.url or f"{lead.source_id}:{lead.title}:{lead.published_at}"
        lead.url_hash = compute_url_hash(seed)
    if not lead.text_fingerprint:
        lead.text_fingerprint = compute_text_fingerprint(lead.combined_text)
    return lead


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class RevisionConflict(ValueError):
    """A newer operator decision exists for this lead."""


class LeadStorage:
    """SQLite repository for one worker. Use one connection per thread."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS leads (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    url_hash TEXT NOT NULL UNIQUE,
                    text_fingerprint TEXT NOT NULL UNIQUE,
                    source_id TEXT NOT NULL,
                    source_name TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    language TEXT NOT NULL,
                    url TEXT NOT NULL,
                    title TEXT NOT NULL,
                    text TEXT NOT NULL,
                    budget_raw TEXT NOT NULL DEFAULT '',
                    published_at TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'new',
                    filter_reason TEXT NOT NULL DEFAULT '',
                    score INTEGER,
                    category TEXT,
                    benchmark_category TEXT,
                    client_budget TEXT,
                    our_baseline TEXT,
                    quoted_price TEXT,
                    reason TEXT,
                    pitch_draft TEXT,
                    llm_model TEXT,
                    notified INTEGER NOT NULL DEFAULT 0,
                    user_status TEXT NOT NULL DEFAULT 'inbox',
                    urgency TEXT NOT NULL DEFAULT 'normal',
                    created_at TEXT NOT NULL,
                    scored_at TEXT,
                    notified_at TEXT,
                    updated_at TEXT
                );
                """
            )
            # Safe schema migration for existing leads.db files
            existing_cols = {
                str(r["name"])
                for r in self._conn.execute("PRAGMA table_info(leads)").fetchall()
            }
            if "user_status" not in existing_cols:
                self._conn.execute(
                    "ALTER TABLE leads ADD COLUMN user_status TEXT NOT NULL DEFAULT 'inbox'"
                )
            if "urgency" not in existing_cols:
                self._conn.execute(
                    "ALTER TABLE leads ADD COLUMN urgency TEXT NOT NULL DEFAULT 'normal'"
                )
            if "updated_at" not in existing_cols:
                self._conn.execute("ALTER TABLE leads ADD COLUMN updated_at TEXT")
            if "revision" not in existing_cols:
                self._conn.execute("ALTER TABLE leads ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")
            self._conn.execute(
                """CREATE TABLE IF NOT EXISTS lead_history (
                    lead_id INTEGER NOT NULL REFERENCES leads(id),
                    revision INTEGER NOT NULL,
                    field TEXT NOT NULL,
                    previous TEXT NOT NULL,
                    current TEXT NOT NULL,
                    changed_at TEXT NOT NULL,
                    PRIMARY KEY (lead_id, revision)
                )"""
            )

            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bot_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_leads_status ON leads(status);"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_leads_score ON leads(score);"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_leads_user_status ON leads(user_status);"
            )

    def exists(self, url_hash: str, text_fingerprint: str) -> bool:
        """Return True if either url_hash or text_fingerprint is already stored."""
        row = self._conn.execute(
            "SELECT 1 FROM leads WHERE url_hash = ? OR text_fingerprint = ? LIMIT 1",
            (url_hash, text_fingerprint),
        ).fetchone()
        return row is not None

    def insert_lead(
        self,
        lead: RawLead,
        status: str = "new",
        filter_reason: str = "",
    ) -> int | None:
        """Insert a lead if neither url_hash nor text_fingerprint exists. Returns row id or None."""
        ensure_hashes(lead)
        if self.exists(lead.url_hash, lead.text_fingerprint):
            return None
        now = _utc_now_iso()
        with self._conn:
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO leads (
                    url_hash, text_fingerprint, source_id, source_name, platform,
                    language, url, title, text, budget_raw, published_at,
                    status, filter_reason, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lead.url_hash,
                    lead.text_fingerprint,
                    lead.source_id,
                    lead.source_name,
                    lead.platform,
                    lead.language,
                    lead.url,
                    lead.title,
                    lead.text,
                    lead.budget_raw,
                    lead.published_at,
                    status,
                    filter_reason,
                    now,
                ),
            )
            if cur.rowcount == 0:
                return None
            return int(cur.lastrowid)

    def update_scored(self, lead_id: int, scored: ScoredLead) -> None:
        """Persist Stage-2 LLM scoring fields for an existing lead."""
        now = _utc_now_iso()
        inferred_urgency = detect_urgency(scored.raw.combined_text)
        with self._conn:
            self._conn.execute(
                """
                UPDATE leads
                SET status = 'scored',
                    score = ?,
                    category = ?,
                    benchmark_category = ?,
                    client_budget = ?,
                    our_baseline = ?,
                    quoted_price = ?,
                    reason = ?,
                    pitch_draft = ?,
                    llm_model = ?,
                    urgency = CASE
                        WHEN urgency = 'hot' OR EXISTS (
                            SELECT 1 FROM lead_history WHERE lead_id = leads.id AND field = 'urgency'
                        ) THEN urgency ELSE ? END,
                    scored_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    scored.score,
                    scored.category,
                    scored.benchmark_category,
                    scored.client_budget,
                    scored.our_baseline,
                    scored.quoted_price,
                    scored.reason,
                    scored.pitch_draft,
                    scored.llm_model,
                    inferred_urgency,
                    now,
                    now,
                    lead_id,
                ),
            )

    def update_status(self, lead_id: int, status: str, reason: str = "") -> None:
        """Update status and optional filter/error reason for a lead."""
        with self._conn:
            self._conn.execute(
                "UPDATE leads SET status = ?, filter_reason = ? WHERE id = ?",
                (status, reason, lead_id),
            )

    def mark_notified(self, lead_id: int) -> None:
        """Mark a lead as successfully sent to Telegram."""
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                "UPDATE leads SET notified = 1, notified_at = ? WHERE id = ?",
                (now, lead_id),
            )

    def get_pending_leads(self, limit: int, exclude_ids: set[int] | None = None) -> list[tuple[int, RawLead]]:
        """Fetch previously collected 'new' leads that were queued by an earlier --max-llm cap."""
        if limit <= 0:
            return []
        rows = self._conn.execute(
            """
            SELECT id, source_id, source_name, platform, language, url, title, text,
                   budget_raw, published_at, url_hash, text_fingerprint
            FROM leads
            WHERE status = 'new'
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit + len(exclude_ids or set()),),
        ).fetchall()
        out: list[tuple[int, RawLead]] = []
        skip = exclude_ids or set()
        for r in rows:
            lid = int(r["id"])
            if lid in skip:
                continue
            out.append(
                (
                    lid,
                    RawLead(
                        source_id=str(r["source_id"]),
                        source_name=str(r["source_name"]),
                        platform=str(r["platform"]),
                        language=str(r["language"]),
                        url=str(r["url"]),
                        title=str(r["title"]),
                        text=str(r["text"]),
                        budget_raw=str(r["budget_raw"]),
                        published_at=str(r["published_at"]),
                        url_hash=str(r["url_hash"]),
                        text_fingerprint=str(r["text_fingerprint"]),
                    ),
                )
            )
            if len(out) >= limit:
                break
        return out

    def get_summary_counts(self) -> dict[str, int]:
        """Return aggregate counts from the leads table."""
        row = self._conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN status = 'scored' THEN 1 ELSE 0 END) AS scored,
                SUM(CASE WHEN status = 'filtered_local' THEN 1 ELSE 0 END) AS filtered_local,
                SUM(CASE WHEN notified = 1 THEN 1 ELSE 0 END) AS notified
            FROM leads
            """
        ).fetchone()
        return {
            "total": int(row["total"] or 0),
            "scored": int(row["scored"] or 0),
            "filtered_local": int(row["filtered_local"] or 0),
            "notified": int(row["notified"] or 0),
        }

    def get_lead_by_id(self, lead_id: int) -> dict | None:
        """Return a single lead row as dict, or None if not found."""
        row = self._conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        return dict(row) if row is not None else None

    def set_user_status(self, lead_id: int, user_status: str, *, expected: int | None = None) -> bool:
        return self._review(lead_id, "user_status", user_status, expected)

    def set_urgency(self, lead_id: int, urgency: str, *, expected: int | None = None) -> bool:
        return self._review(lead_id, "urgency", urgency, expected)

    def _review(self, lead_id: int, field: str, value: str, expected: int | None) -> bool:
        choices = {"user_status": VALID_USER_STATUSES, "urgency": VALID_URGENCIES}
        if field not in choices or value not in choices[field]:
            raise ValueError("Invalid review action")
        if expected is not None and (type(expected) is not int or expected < 0):
            raise ValueError("Invalid revision")
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            row = self.get_lead_by_id(lead_id)
            if row is None:
                return False
            if expected is not None and row["revision"] != expected:
                raise RevisionConflict("Reopen the updated lead")
            if row[field] == value:
                return True
            when = _utc_now_iso()
            revision = row["revision"] + 1
            self._conn.execute(
                f"UPDATE leads SET {field} = ?, updated_at = ?, revision = ? WHERE id = ?",
                (value, when, revision, lead_id),
            )
            self._conn.execute(
                "INSERT INTO lead_history (lead_id,revision,field,previous,current,changed_at) VALUES (?,?,?,?,?,?)",
                (lead_id, revision, field, row[field], value, when),
            )
        return True

    def history(self, lead_id: int, limit: int = 20) -> list[dict]:
        if not 1 <= limit <= 100:
            raise ValueError("History limit must be between 1 and 100")
        return [dict(row) for row in self._conn.execute(
            "SELECT * FROM lead_history WHERE lead_id = ? ORDER BY revision DESC LIMIT ?", (lead_id, limit)
        )]

    def list_leads_by_view(self, view: str, min_score: int = 7) -> list[dict]:
        """Return leads for a CRM view, with hot leads prioritized first."""
        if view == "inbox":
            rows = self._conn.execute(
                """
                SELECT * FROM leads
                WHERE status = 'scored' AND score >= ? AND user_status = 'inbox'
                ORDER BY CASE WHEN urgency = 'hot' THEN 0 ELSE 1 END, score DESC, id DESC
                """,
                (min_score,),
            ).fetchall()
        elif view in {"replied", "in_progress", "done", "skipped"}:
            rows = self._conn.execute(
                """
                SELECT * FROM leads
                WHERE status = 'scored' AND user_status = ?
                ORDER BY CASE WHEN urgency = 'hot' THEN 0 ELSE 1 END, updated_at DESC, id DESC
                """,
                (view,),
            ).fetchall()
        elif view == "hot":
            rows = self._conn.execute(
                """
                SELECT * FROM leads
                WHERE status = 'scored'
                  AND urgency = 'hot'
                  AND user_status IN ('inbox', 'replied', 'in_progress')
                  AND (user_status != 'inbox' OR score >= ?)
                ORDER BY CASE user_status
                    WHEN 'in_progress' THEN 0
                    WHEN 'replied' THEN 1
                    ELSE 2
                END, score DESC, id DESC
                """,
                (min_score,),
            ).fetchall()
        else:
            return []
        return [dict(r) for r in rows]

    def get_crm_counts(self, min_score: int = 7) -> dict[str, int]:
        """Return counts for each CRM bucket shown in the Telegram bot."""
        row = self._conn.execute(
            """
            SELECT
                SUM(CASE WHEN status = 'scored' AND score >= ? AND user_status = 'inbox' THEN 1 ELSE 0 END) AS inbox,
                SUM(CASE WHEN status = 'scored' AND user_status = 'replied' THEN 1 ELSE 0 END) AS replied,
                SUM(CASE WHEN status = 'scored' AND user_status = 'in_progress' THEN 1 ELSE 0 END) AS in_progress,
                SUM(CASE WHEN status = 'scored' AND urgency = 'hot'
                              AND user_status IN ('inbox', 'replied', 'in_progress')
                              AND (user_status != 'inbox' OR score >= ?) THEN 1 ELSE 0 END) AS hot,
                SUM(CASE WHEN status = 'scored' AND user_status = 'done' THEN 1 ELSE 0 END) AS done,
                SUM(CASE WHEN status = 'scored' AND user_status = 'skipped' THEN 1 ELSE 0 END) AS skipped
            FROM leads
            """,
            (min_score, min_score),
        ).fetchone()
        return {
            "inbox": int(row["inbox"] or 0),
            "replied": int(row["replied"] or 0),
            "in_progress": int(row["in_progress"] or 0),
            "hot": int(row["hot"] or 0),
            "done": int(row["done"] or 0),
            "skipped": int(row["skipped"] or 0),
        }

    def get_bot_state(self, key: str, default: str = "") -> str:
        """Read persistent Telegram bot key-value state (e.g., last_update_id)."""
        row = self._conn.execute(
            "SELECT value FROM bot_state WHERE key = ?", (key,)
        ).fetchone()
        return str(row["value"]) if row is not None else default

    def set_bot_state(self, key: str, value: str) -> None:
        """Upsert persistent Telegram bot key-value state."""
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO bot_state (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )

    def close(self) -> None:
        """Close the SQLite connection cleanly."""
        self._conn.close()
