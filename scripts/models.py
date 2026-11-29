"""Shared data models for collected and scored freelance leads."""

from __future__ import annotations

import re
from dataclasses import dataclass, field


def _alnum_prefix(val: str) -> str:
    return re.sub(r"[^0-9a-zа-яё]+", "", val.lower(), flags=re.UNICODE)


@dataclass(slots=True)
class RawLead:
    """Normalized raw lead collected from any enabled source."""

    source_id: str
    source_name: str
    platform: str
    language: str
    url: str
    title: str
    text: str
    budget_raw: str = ""
    published_at: str = ""
    url_hash: str = field(default="")
    text_fingerprint: str = field(default="")

    @property
    def combined_text(self) -> str:
        """Return title and body combined cleanly for filtering and scoring."""
        title = self.title.strip()
        body = self.text.strip()
        if title and body:
            t_norm = _alnum_prefix(title)
            b_norm = _alnum_prefix(body[: len(title) + 40])
            if t_norm and t_norm not in b_norm:
                return f"{title}\n{body}"
        return body or title


@dataclass(slots=True)
class ScoredLead:
    """Lead enriched with Stage-2 LLM evaluation and Golden Rule pricing."""

    raw: RawLead
    score: int
    category: str
    benchmark_category: str
    client_budget: str
    our_baseline: str
    quoted_price: str
    reason: str
    pitch_draft: str
    llm_model: str = ""
