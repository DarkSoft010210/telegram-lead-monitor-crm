"""Stage 1 free local pre-LLM filter (project-only, niche-matched, anti-spam)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from models import RawLead

# Strict full-time / office / employment exclusions (RU + EN)
_FULLTIME_PATTERNS = (
    r"в\s+штат",
    r"на\s+постоянную\s+работу",
    r"постоянная\s+занятость",
    r"полная\s+занятость",
    r"(?:тип|формат|график)\s+работы\s*:\s*постоян",
    r"в\s+(?:ооо|пао|ао|зао)\s+[«\"]",
    r"(?<!\w)оклад(?:ом|а|у)?(?!\w)",
    r"(?<!\w)5\s*/\s*2(?!\w)",
    r"(?<!\w)офис(?:е|а|у|ом|ный|ная|ное|ные)?(?!\w)",
    r"(?<!microsoft\s)(?<!ms\s)(?<!\w)office(?!\w)",
    r"тк\s+рф",
    r"оформление\s+по\s+тк",
    r"испытательный\s+срок",
    r"(?<!\w)соцпакет(?!\w)",
    r"(?<!\w)дмс(?!\w)",
    r"(?<!\w)hr(?:\s+менеджер|\s+специалист|\b)(?!\w)",
    r"отклик(?:аться|нуться)\s+с\s+резюме",
    r"(?<!\w)резюме\s+(?:на|в|отправлять|присылать)(?!\w)",
    r"#fulltime",
    r"(?<!\w)full[- ]?time(?!\w)",
    r"(?<!\w)salary(?!\w)",
    r"(?<!\w)on[- ]?site(?!\w)",
    r"(?<!\w)onsite(?!\w)",
    r"(?<!\w)w2(?!\w)",
    r"permanent\s+role",
    r"(?<!\w)internship(?!\w)",
    r"(?<!\w)стажировка(?!\w)",
)

# Self-promo / job-seeker / spam ads (never client orders)
_SELF_PROMO_PATTERNS = (
    r"\[for\s*hire\]",
    r"(?<!\w)for\s+hire(?!\w)",
    r"ищу\s+работу",
    r"в\s+поиске\s+работы",
    r"ищете\s+(?:веб[- ]?дизайнера|разработчика|программиста|специалиста)",
    r"предлагаю\s+услуги",
    r"оказываю\s+услуги",
    r"выполню\s+заказы",
    r"мой\s+проект\s*[—\-–:]",
    r"партнерская\s+программа",
    r"прогрев\s+аккаунтов",
    r"(?<!\w)erid\s*:",
    r"#реклама",
    r"подписывайся\s+на\s+канал",
    r"leadradar",
    r"контакт(?:ы)?\s+заказчика\s*[—\-–:]?\s*в\s+(?:боте|нашем\s+боте|leadradar|приложении|канале)",
    r"как\s+перестать\s+постоянно\s+искать\s+заказчик",
    r"подборк[аиу]\s+(?:свежих\s+)?заказов\s+в\s+бот",
    r"бот[- ]?агрегатор",
    r"получить\s+контакт(?:ы)?\s+(?:в\s+боте|по\s+подписке)",
    r"доступ\s+к\s+контактам",
    r"смотреть\s+контакт(?:ы)?\s+в\s+боте",
)

# Out-of-niche tasks (dropped unless strong engineering stack signal is also present)
_OUT_OF_NICHE_PATTERNS = (
    r"логотип",
    r"logo\s+design",
    r"фирменный\s+стиль",
    r"брендбук",
    r"веб[- ]?дизайнер",
    r"дизайнер\s+(?:продукта|для|инстаграм|постов|интерфейс)",
    r"баннер(?:ов|ы|а)?",
    r"афиш[аиуе]",
    r"открыт[оа]к",
    r"обложк[аиу]",
    r"инфографик",
    r"презентаци[яию]",
    r"иллюстрац",
    r"3d[- ]?модел",
    r"монтаж\s+видео",
    r"видеомонтаж",
    r"видеограф",
    r"ии[- ]?(?:ролик|видео|фото|креатор)",
    r"обработк[аеу]\s+видео",
    r"video\s+edit(?:ing|or)",
    r"short\s+videos?",
    r"organic\s+traffic",
    r"streamers?",
    r"копирайт(?:инг|ер)",
    r"корректор",
    r"редактор\s+текст",
    r"вычитк",
    r"контент[- ]?(?:ассистент|мейкер|менеджер)",
    r"написание\s+текст",
    r"написать\s+стать",
    r"магистерск",
    r"дипломн(?:ая|ой|ую)\s+работ",
    r"курсов(?:ая|ой|ую)\s+работ",
    r"аранжировк",
    r"озвучк",
    r"оператор\s+колл[- ]?центра",
    r"менеджер\s+по\s+продажам",
    r"менеджер(?:ы)?\s+по\s+развитию",
    r"продакт[- ]?менеджер",
    r"бизнес[- ]?аналитик",
    r"аналитик\s+1с",
    r"руководитель\s+gr",
    r"интернет[- ]?маркетолог",
    r"маркетолог",
    r"таргетолог",
    r"контекстн(?:ая|ой)\s+реклам",
    r"яндекс\s+директ",
    r"seo[- ]?(?:специалист|продвижен)",
    r"продвижение\s+сайт",
    r"авитолог",
    r"(?<!\w)smm(?!\w)",
    r"(?<!\w)смм(?!\w)",
    r"продвижение\s+(?:в\s+соц|аккаунта|инстаграм|вк|психолога)",
    r"увеличение\s+просмотров",
    r"накрутк",
    r"вёрстка\s+книг",
    r"верстка\s+книг",
)

# Strong engineering signals that override generic out-of-niche terms (e.g. "video downloader bot in Python")
_STRONG_DEV_SIGNALS = (
    r"(?<!\w)python(?!\w)",
    r"(?<!\w)c\+\+(?!\w)",
    r"(?<!\w)aiogram(?!\w)",
    r"(?<!\w)telethon(?!\w)",
    r"(?<!\w)discord\.py(?!\w)",
    r"(?<!\w)fastapi(?!\w)",
    r"(?<!\w)flask(?!\w)",
    r"(?<!\w)playwright(?!\w)",
    r"(?<!\w)selenium(?!\w)",
    r"(?<!\w)scrapy(?!\w)",
    r"(?<!\w)httpx(?!\w)",
    r"(?<!\w)n8n(?!\w)",
    r"make\.com",
    r"(?<!\w)rag(?!\w)",
    r"(?<!\w)llm(?!\w)",
    r"(?<!\w)openai(?!\w)",
    r"(?<!\w)gpt(?:-\d)?(?!\w)",
    r"(?<!\w)claude(?!\w)",
    r"(?<!\w)gemini(?!\w)",
    r"(?<!\w)api(?!\w)",
    r"webhook|вебхук",
    r"(?<!\w)crm(?!\w)",
    r"amocrm|амосрм",
    r"bitrix|битрикс",
    r"парсер|парсинг|parser|scraper|scraping",
    r"telegram\s+mini\s+app|mini\s+app|\btma\b",
    r"телеграм[- ]?бот|telegram[- ]?bot|discord[- ]?bot|дискорд[- ]?бот",
    r"(?<!\w)docker(?!\w)",
    r"(?<!\w)vps(?!\w)",
    r"postgresql|sqlite|sql|redis",
)

# Positive Target Niche signals required for any lead to advance to Stage 2
_POSITIVE_NICHE_SIGNALS = _STRONG_DEV_SIGNALS + (
    r"(?<!\w)bot(?:s)?(?!\w)",
    r"(?<!\w)бот(?:а|у|ом|е|ов|ы)?(?!\w)",
    r"(?<!\w)telegram(?!\w)|телеграм",
    r"(?<!\w)discord(?!\w)|дискорд",
    r"автоматизац|automation|workflow",
    r"(?<!\w)make\b(?=.{0,40}(?:integromat|scenario|workflow|сценари|автоматизац|crm|api))",
    r"google\s*sheets|гугл\s*таблиц|(?<!\w)sheets(?!\w)",
    r"(?<!\w)excel(?!\w)",
    r"(?<!\w)notion(?!\w)",
    r"(?<!\w)airtable(?!\w)",
    r"(?:интеграц|подключ|при[её]м|оплат).{0,25}(?:yookassa|юкасс|сбп)|yookassa|юкасс",
    r"(?<!\w)landing(?!\w)|лендинг",
    r"(?<!\w)mvp(?!\w)",
    r"website|web\s+app|веб[- ]?приложен|(?<!\w)site(?!\w)",
    r"(?<!\w)сайт(?:а|у|ом|е|ов|ы)?(?!\w)",
    r"(?<!\w)script(?:s|ing)?(?!\w)|скрипт(?:а|у|ом|е|ов|ы)?",
    r"интеграц|integration",
    r"(?<!\w)фикс(?!\w)|почин(?:ить|ка)|доработ(?:ать|ка)|ремонт\s+скрипт",
    r"(?<!\w)баг(?:а|и|ов)?(?!\w)|bug\s*fix",
    r"(?<!\w)react(?!\w)|frontend|backend|бэкенд|фронтенд",
    r"(?<!\w)ии(?!\w)(?!\s*[-–]\s*(?:ролик|видео|фото|креатор))|нейросет|ai\s+(?:agent|assistant|bot|integration)",
)

_FULLTIME_RE = re.compile("|".join(_FULLTIME_PATTERNS), re.IGNORECASE)
_SELF_PROMO_RE = re.compile("|".join(_SELF_PROMO_PATTERNS), re.IGNORECASE)
_OUT_OF_NICHE_RE = re.compile("|".join(_OUT_OF_NICHE_PATTERNS), re.IGNORECASE)
_STRONG_DEV_RE = re.compile("|".join(_STRONG_DEV_SIGNALS), re.IGNORECASE)
_POSITIVE_NICHE_RE = re.compile("|".join(_POSITIVE_NICHE_SIGNALS), re.IGNORECASE)


@dataclass(slots=True)
class FilterResult:
    """Result of Stage-1 local filtering."""

    passed: bool
    reason: str = ""


def filter_lead_local(
    lead: RawLead,
    excluded_platforms: list[str] | None = None,
) -> FilterResult:
    """Apply zero-cost regex/keyword rules before incurring any LLM API call."""
    text = lead.combined_text
    if len(text.strip()) < 20:
        return FilterResult(False, "too_short")

    text_lower = text.lower()
    url_lower = lead.url.lower()

    if excluded_platforms:
        for domain in excluded_platforms:
            dom = domain.lower().strip()
            if dom and (dom in url_lower or dom in text_lower):
                return FilterResult(False, f"excluded_platform:{dom}")

    if m := _FULLTIME_RE.search(text):
        return FilterResult(False, f"fulltime_or_hr:{m.group(0).strip()}")

    if m := _SELF_PROMO_RE.search(text):
        return FilterResult(False, f"self_promo:{m.group(0).strip()}")

    has_strong_dev = bool(_STRONG_DEV_RE.search(text))
    if not has_strong_dev:
        if m := _OUT_OF_NICHE_RE.search(text):
            return FilterResult(False, f"out_of_niche:{m.group(0).strip()}")

    # Reddit r/forhire / r/freelance_forhire posts must not be non-hiring chatter
    if lead.platform == "reddit":
        if lead.source_id in ("reddit_forhire", "reddit_freelance_forhire") and "[hiring]" not in text_lower:
            return FilterResult(False, "reddit_not_hiring_tag")
        if lead.source_id in ("reddit_slavelabour", "reddit_donedirtcheap") and "[task]" not in text_lower:
            return FilterResult(False, "reddit_not_task_tag")

    if not _POSITIVE_NICHE_RE.search(text):
        return FilterResult(False, "no_niche_signal")

    return FilterResult(True, "ok")
