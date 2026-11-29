"""Stage 2 LLM Lead Scorer with Golden Client-Budget Rule enforcement."""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

import httpx

from config import Settings
from models import RawLead, ScoredLead

logger = logging.getLogger(__name__)

VALID_CATEGORIES = ("Bot", "AI", "Parser", "Web", "Integration", "Fix")

_BENCHMARK_CATEGORY_FALLBACK = {
    "Bot": "bots",
    "AI": "ai_llm",
    "Parser": "parsers",
    "Web": "web_mvp_fixes",
    "Integration": "integrations",
    "Fix": "web_mvp_fixes",
}

_UNSPECIFIED_BUDGET_MARKERS = (
    "не указан",
    "not specified",
    "договор",
    "tbd",
    "negotiable",
    "none",
    "unknown",
    "n/a",
    "0",
)

_FALLBACK_OPENROUTER_MODELS = (
    "particle-ai/particle-1:free",
    "nvidia/nemotron-3-ultra-550b-a55b:free",
    "baidu/ernie-5.5-flash-preview:free",
    "openrouter/free",
)

_COOLDOWN_SECONDS = 300.0
_MODEL_COOLDOWN_UNTIL: dict[str, float] = {}


def _order_openrouter_candidates(primary: str, now: float | None = None) -> list[str]:
    """Place non-cooled-down OpenRouter models first so 429-throttled models aren't retried every call."""
    ts = time.monotonic() if now is None else now
    all_models = [primary]
    if primary.endswith(":free"):
        for fb in _FALLBACK_OPENROUTER_MODELS:
            if fb != primary:
                all_models.append(fb)
    ready = [m for m in all_models if _MODEL_COOLDOWN_UNTIL.get(m, 0.0) <= ts]
    cooled = [m for m in all_models if _MODEL_COOLDOWN_UNTIL.get(m, 0.0) > ts]
    return ready + cooled

_NUMBER_RE = re.compile(
    r"(\d+(?:[\s.,]\d{3})*(?:[.,]\d+)?)\s*(k|к|тыс\.?)?",
    re.IGNORECASE,
)


def _build_benchmark_summary(pricing: dict[str, Any]) -> str:
    categories = pricing.get("categories", {})
    lines = []
    for key, cat in categories.items():
        tiers = cat.get("tiers", {})
        eco = tiers.get("economy", {})
        std = tiers.get("standard", {})
        biz = tiers.get("business", {})
        lines.append(
            f"- {key} ({cat.get('label', key)}): "
            f"min {cat.get('min_rub')} RUB / ${cat.get('min_usd')} USD | "
            f"tiers RUB [{eco.get('price_rub')}/{std.get('price_rub')}/{biz.get('price_rub')}], "
            f"USD [${eco.get('price_usd')}/${std.get('price_usd')}/${biz.get('price_usd')}]"
        )
    return "\n".join(lines)


def _format_baseline(cat_data: dict[str, Any], language: str) -> str:
    min_rub = int(cat_data.get("min_rub", 2000))
    min_usd = int(cat_data.get("min_usd", 30))
    rub_fmt = f"{min_rub:,} ₽".replace(",", " ")
    if language == "en":
        return f"${min_usd} (~{rub_fmt})"
    return f"{rub_fmt} (~${min_usd})"


def _parse_money_to_rub_and_usd(
    budget_str: str, fx_rub_per_usd: float
) -> tuple[float | None, float | None, str]:
    """Extract numeric RUB, USD equivalents, and detected native currency ('RUB'|'USD')."""
    s = (budget_str or "").strip()
    if not s:
        return None, None, ""
    low = s.lower()
    if any(
        marker == low or (marker in low and not re.search(r"\d", low))
        for marker in _UNSPECIFIED_BUDGET_MARKERS
    ):
        return None, None, ""

    matches = list(_NUMBER_RE.finditer(s))
    if not matches:
        return None, None, ""

    amounts: list[float] = []
    for m in matches:
        raw_num = m.group(1).replace(" ", "")
        # Handle 10.000 or 10,000 thousands separator vs decimal
        if re.match(r"^\d{1,3}(?:[.,]\d{3})+$", raw_num):
            raw_num = raw_num.replace(".", "").replace(",", "")
        else:
            raw_num = raw_num.replace(",", ".")
        try:
            val = float(raw_num)
        except ValueError:
            continue
        if m.group(2):  # 'k', 'к', or 'тыс' suffix
            val *= 1000.0
        if val > 0:
            amounts.append(val)

    if not amounts:
        return None, None, ""

    val = max(amounts)

    is_usd = bool(re.search(r"\$|usd|usdt|usdc|busd|eur|€", low))
    is_rub = bool(re.search(r"₽|руб|rub|\bр\b|тыс", low))

    if is_usd and not is_rub:
        return val * fx_rub_per_usd, val, "USD"
    if is_rub and not is_usd:
        return val, val / fx_rub_per_usd, "RUB"
    # Heuristic fallback if currency omitted
    if val >= 500:
        return val, val / fx_rub_per_usd, "RUB"
    return val * fx_rub_per_usd, val, "USD"


def _strip_json_fences(raw_text: str) -> str:
    text = raw_text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return text[start : end + 1]
    return text


def _build_prompts(lead: RawLead, benchmark_summary: str) -> tuple[str, str]:
    lang_label = "Russian (RU)" if lead.language == "ru" else "English (EN)"
    payout_note = (
        "RU payout: Самозанятый (НПД), чек, МИР/СБП."
        if lead.language == "ru"
        else "EN payout: Web3 crypto (USDT/USDC/ETH/BNB) or official invoice via Solar Staff. NEVER mention PayPal/Payoneer/Wise."
    )

    system_prompt = (
        "You are a senior freelance software engineer evaluating project leads for a Python/C++ developer.\n"
        "Target stack: Python, C++, FastAPI, Telegram/Discord bots (aiogram/Telethon/discord.py), "
        "Telegram Mini Apps (TMA), AI/LLM/RAG agents, web scrapers (Playwright/Scrapy/BeautifulSoup), "
        "n8n/Make automation, API/CRM/Sheets/YooKassa/Crypto integrations, landing pages/MVPs, bug fixes, Linux VPS/Docker.\n"
        "STRICT RULES:\n"
        "1. Score 1-3 for full-time/office/HR jobs, spam, unclear tasks, out-of-niche design/copywriting, or severely underpaid tasks.\n"
        "2. Score 7-10 ONLY for concrete project-based freelance orders matching our stack with fair/good budget.\n"
        "3. GOLDEN CLIENT-BUDGET RULE (NON-NEGOTIABLE): If the client states a budget HIGHER than our minimum floor for that category, "
        "you MUST set quoted_price to the client's stated budget verbatim (NEVER undercut down to our minimum). "
        "If no budget is stated, set quoted_price to an appropriate Economy/Standard/Business benchmark price >= our minimum.\n"
        "4. Write pitch_draft in the lead's language (" + lang_label + "): 3-5 concise, natural, human-like lines with matched stack, "
        "clean Git/VPS delivery, budget alignment, and 1 concrete clarifying question. Zero fake employers or fake corporate experience. "
        + payout_note + "\n"
        "5. ALWAYS write the \"reason\" field strictly in natural, concise Russian (на русском языке, 1 короткая строка), even for English leads.\n\n"
        "Pricing Benchmarks:\n"
        f"{benchmark_summary}\n\n"
        "Return ONLY valid JSON with these exact keys:\n"
        '{\n'
        '  "score": <int 1..10>,\n'
        '  "category": "<Bot|AI|Parser|Web|Integration|Fix>",\n'
        '  "benchmark_category": "<bots|tma|ai_llm|parsers|integrations|automation|web_mvp_fixes|devops_deploy>",\n'
        '  "client_budget": "<stated budget verbatim, or \'Не указан\'>",\n'
        '  "our_baseline": "<matching min_rub/min_usd from benchmarks>",\n'
        '  "quoted_price": "<client_budget if client_budget > our_min, else our benchmark quote>",\n'
        '  "reason": "<1 concise line STRICTLY IN RUSSIAN explaining score and pricing decision>",\n'
        '  "pitch_draft": "<ready-to-copy pitch text in lead language>"\n'
        '}'
    )

    budget_line = lead.budget_raw or "Not explicitly parsed"
    user_prompt = (
        f"Source: {lead.source_name} ({lead.platform}, lang={lead.language})\n"
        f"URL: {lead.url}\n"
        f"Parsed budget field: {budget_line}\n"
        f"Lead content:\n{lead.combined_text[:3000]}"
    )
    return system_prompt, user_prompt


def _enforce_golden_rule(
    parsed: dict[str, Any],
    lead: RawLead,
    pricing: dict[str, Any],
) -> ScoredLead:
    categories = pricing.get("categories", {})
    fx = float(pricing.get("metadata", {}).get("fx_reference_rub_per_usd", 95))

    raw_cat = str(parsed.get("category", "Fix")).strip()
    category = raw_cat if raw_cat in VALID_CATEGORIES else "Fix"

    bench_cat = str(parsed.get("benchmark_category", "")).strip()
    if bench_cat not in categories:
        bench_cat = _BENCHMARK_CATEGORY_FALLBACK.get(category, "web_mvp_fixes")

    cat_data = categories.get(bench_cat, {})
    min_rub = float(cat_data.get("min_rub", 2000))
    min_usd = float(cat_data.get("min_usd", 30))
    our_baseline = _format_baseline(cat_data, lead.language)

    client_budget = str(parsed.get("client_budget") or "").strip()
    if not client_budget or client_budget.lower() in ("none", "null"):
        client_budget = lead.budget_raw.strip() or (
            "Не указан" if lead.language == "ru" else "Not specified"
        )
    elif lead.budget_raw and any(m in client_budget.lower() for m in ("не указан", "not specified")):
        if re.search(r"\d", lead.budget_raw):
            client_budget = lead.budget_raw.strip()

    try:
        score = max(1, min(10, int(parsed.get("score", 5))))
    except (ValueError, TypeError):
        score = 5

    quoted_price = str(parsed.get("quoted_price") or "").strip()
    reason = str(parsed.get("reason") or "").strip()
    pitch_draft = str(parsed.get("pitch_draft") or "").strip()

    client_rub, client_usd, native_ccy = _parse_money_to_rub_and_usd(client_budget, fx)
    quoted_rub, quoted_usd, _ = _parse_money_to_rub_and_usd(quoted_price, fx)

    if client_rub is not None and client_usd is not None:
        if native_ccy == "USD":
            client_amt, floor_amt = client_usd, min_usd
            quoted_amt = quoted_usd
        else:
            client_amt, floor_amt = client_rub, min_rub
            quoted_amt = quoted_rub

        is_higher = client_amt > floor_amt
        is_far_below = client_amt < (floor_amt * 0.65)
        is_slightly_below = (floor_amt * 0.65) <= client_amt < floor_amt

        if is_higher:
            # Golden Client-Budget Rule: ALWAYS quote client's stated budget verbatim if higher than floor.
            if quoted_amt is None or quoted_amt < client_amt * 0.98:
                quoted_price = client_budget
        elif is_far_below:
            score = min(score, 4)
            note = "Бюджет существенно ниже минимального порога"
            if note.lower() not in reason.lower():
                reason = f"{reason} ({note})".strip()
            if not quoted_price:
                quoted_price = f"от {our_baseline}" if lead.language == "ru" else f"from {our_baseline}"
        elif is_slightly_below:
            score = min(score, 6)
            if not quoted_price:
                quoted_price = f"от {our_baseline}" if lead.language == "ru" else f"from {our_baseline}"
        else:
            if not quoted_price:
                quoted_price = client_budget
    else:
        # No numeric budget stated: enforce floor >= our_min
        if quoted_rub is None or quoted_rub < min_rub * 0.95:
            quoted_price = f"от {our_baseline}" if lead.language == "ru" else f"from {our_baseline}"

    if not reason:
        reason = "Оценено по стеку и ценовым ориентирам проекта"

    return ScoredLead(
        raw=lead,
        score=score,
        category=category,
        benchmark_category=bench_cat,
        client_budget=client_budget,
        our_baseline=our_baseline,
        quoted_price=quoted_price,
        reason=reason,
        pitch_draft=pitch_draft,
    )


class LeadScorer:
    """Calls OpenRouter/Gemini/OpenAI to score leads and apply pricing benchmarks."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.pricing = settings.pricing_benchmarks
        self.benchmark_summary = _build_benchmark_summary(self.pricing)

    @property
    def active_model(self) -> str:
        p = self.settings.llm_provider
        if p == "gemini":
            return self.settings.gemini_model
        if p == "openai":
            return self.settings.openai_model
        return self.settings.openrouter_model

    def has_api_key(self) -> bool:
        p = self.settings.llm_provider
        if p == "gemini":
            return bool(self.settings.gemini_api_key)
        if p == "openai":
            return bool(self.settings.openai_api_key)
        return bool(self.settings.openrouter_api_key)

    def _call_openai_compatible(
        self,
        client: httpx.Client,
        base_url: str,
        api_key: str,
        model: str,
        system_prompt: str,
        user_prompt: str,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[str, str]:
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        if extra_headers:
            headers.update(extra_headers)

        url = f"{base_url}/chat/completions"
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        for attempt in range(2):
            payload = {
                "model": model,
                "messages": messages,
                "temperature": 0.2,
                "max_tokens": 2400,
            }
            resp = client.post(url, headers=headers, json=payload)
            if resp.status_code == 400 and len(messages) == 2:
                # Some providers/models reject separate system role; fold into user message
                messages = [
                    {
                        "role": "user",
                        "content": f"{system_prompt}\n\n---\n\n{user_prompt}",
                    }
                ]
                continue
            if resp.status_code == 429 and "upstream_provider_shared_pool" in resp.text:
                # Shared free upstream pool is congested; fail fast to cascade fallback
                resp.raise_for_status()
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < 1:
                backoff = 2.0
                logger.warning(
                    "LLM HTTP %s on %s; retrying in %.1fs",
                    resp.status_code,
                    model,
                    backoff,
                )
                time.sleep(backoff)
                continue
            resp.raise_for_status()
            data = resp.json()
            actual_model = str(data.get("model") or model)
            content = str(data["choices"][0]["message"].get("content") or "")
            return content, actual_model

        raise RuntimeError(f"LLM call failed after retries on {model}")

    def _score_via_openrouter(
        self,
        client: httpx.Client,
        sys_prompt: str,
        user_prompt: str,
    ) -> tuple[dict[str, Any], str]:
        primary = self.settings.openrouter_model
        candidates = _order_openrouter_candidates(primary)

        extra = {
            "HTTP-Referer": "https://github.com/workoverall/lead-pipeline",
            "X-Title": "Workoverall Freelance Lead Monitor",
        }
        last_exc: Exception | None = None
        for idx, model in enumerate(candidates):
            try:
                raw_content, actual_model = self._call_openai_compatible(
                    client,
                    self.settings.openrouter_base_url,
                    self.settings.openrouter_api_key,
                    model,
                    sys_prompt,
                    user_prompt,
                    extra_headers=extra,
                )
                cleaned = _strip_json_fences(raw_content)
                parsed = json.loads(cleaned)
                if not isinstance(parsed, dict):
                    raise TypeError("LLM response JSON is not an object")
                return parsed, actual_model
            except (httpx.HTTPStatusError, json.JSONDecodeError, TypeError, ValueError, KeyError) as exc:
                last_exc = exc
                if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (429, 502, 503):
                    _MODEL_COOLDOWN_UNTIL[model] = time.monotonic() + _COOLDOWN_SECONDS
                    logger.warning(
                        "Cooling down OpenRouter model %s for %ds after HTTP %s",
                        model,
                        int(_COOLDOWN_SECONDS),
                        exc.response.status_code,
                    )
                if idx + 1 < len(candidates):
                    logger.warning(
                        "OpenRouter %s unavailable (%s); trying fallback %s",
                        model,
                        type(exc).__name__,
                        candidates[idx + 1],
                    )
                    time.sleep(0.3)
                    continue
                raise

        raise RuntimeError(f"All OpenRouter models failed: {last_exc}")

    def _call_gemini(
        self,
        client: httpx.Client,
        system_prompt: str,
        user_prompt: str,
    ) -> str:
        model = self.settings.gemini_model
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent"
        )
        headers = {
            "x-goog-api-key": self.settings.gemini_api_key,
            "Content-Type": "application/json",
        }
        payload = {
            "contents": [
                {"role": "user", "parts": [{"text": f"{system_prompt}\n\n---\n\n{user_prompt}"}]}
            ],
            "generationConfig": {"temperature": 0.2, "maxOutputTokens": 900},
        }
        for attempt in range(3):
            resp = client.post(url, headers=headers, json=payload)
            if resp.status_code in (429, 500, 503) and attempt < 2:
                time.sleep(2.0 * (2**attempt))
                continue
            resp.raise_for_status()
            data = resp.json()
            return str(data["candidates"][0]["content"]["parts"][0]["text"])
        raise RuntimeError(f"Gemini call failed after retries on {model}")

    def score_lead(self, lead: RawLead, client: httpx.Client | None = None) -> ScoredLead:
        """Evaluate a lead via configured LLM and enforce Golden Client-Budget Rule."""
        if not self.has_api_key():
            raise RuntimeError(
                f"Missing API key for LLM_PROVIDER={self.settings.llm_provider}"
            )

        sys_prompt, user_prompt = _build_prompts(lead, self.benchmark_summary)
        own_client = client is None
        http = client or httpx.Client(timeout=httpx.Timeout(45.0))
        try:
            provider = self.settings.llm_provider
            used_model = self.active_model
            if provider == "gemini":
                raw_content = self._call_gemini(http, sys_prompt, user_prompt)
                parsed = json.loads(_strip_json_fences(raw_content))
            elif provider == "openai":
                raw_content, used_model = self._call_openai_compatible(
                    http,
                    "https://api.openai.com/v1",
                    self.settings.openai_api_key,
                    self.settings.openai_model,
                    sys_prompt,
                    user_prompt,
                )
                parsed = json.loads(_strip_json_fences(raw_content))
            else:
                parsed, used_model = self._score_via_openrouter(
                    http, sys_prompt, user_prompt
                )
        finally:
            if own_client:
                http.close()

        if not isinstance(parsed, dict):
            raise TypeError("LLM response JSON is not an object")

        scored = _enforce_golden_rule(parsed, lead, self.pricing)
        scored.llm_model = used_model
        return scored
