"""Разбор записи от человека: доход или расход, дата, название и сумма."""

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.core.money import NO_NAME, SeveralAmounts, parse_expense

_INCOME = re.compile(
    r"^\W*(?:\+|(?:аванс|преми[яюи]|подработк)\w*)"
    r"|(?<!\w)(?:доход|зарплат|стипенди|oylik|maosh|stipendiya|daromad)\w*",
    re.IGNORECASE)
_DAYS = {"сегодня": 0, "вчера": 1, "позавчера": 2, "bugun": 0, "kecha": 1}
_DAY_WORD = re.compile(rf"(?<!\w)(?:{'|'.join(_DAYS)})(?!\w)", re.IGNORECASE)
# «25.12» или «25.12.2026», но не вес вроде «02.10 кг»
_DATE = re.compile(r"(?<![\d.,])(\d{2})\.(\d{2})(?:\.(\d{4}))?(?![\d.,])(?!\s*(?:кг|г|л|мл|шт|kg|l)(?!\w))",
                   re.IGNORECASE)


class BadDate(ValueError):
    """Такой даты нет, или она ещё не наступила."""


@dataclass
class Entry:
    merchant: str
    amount_tiyin: int
    direction: str
    happened_at: datetime | None  # UTC; None — прямо сейчас


def at_noon(day: date, tz: ZoneInfo) -> datetime:
    """Время неизвестно, поэтому ставим полдень: день точно не сдвинется."""
    return datetime.combine(day, time(12), tz).astimezone(UTC).replace(tzinfo=None)


def _parse(text: str) -> tuple[str, int] | None:
    try:
        return parse_expense(text)
    except SeveralAmounts:
        return None


def _day(m: re.Match, today: date) -> date:
    try:
        day = date(int(m[3] or today.year), int(m[2]), int(m[1]))
        if not m[3] and day > today:
            day = day.replace(year=today.year - 1)  # «30.12» в январе это прошлый год
    except ValueError:
        raise BadDate from None
    if day > today:
        raise BadDate
    return day


def parse_day(text: str, today: date) -> date | None:
    """Только дата: «12.12», «12.12.2026», «вчера». None, если это не дата."""
    text = text.strip().lower()
    if text in _DAYS:
        return today - timedelta(days=_DAYS[text])
    m = re.fullmatch(r"(\d{1,2})[./](\d{1,2})(?:[./](\d{4}))?", text)
    return _day(m, today) if m else None


def parse_entry(text: str, timezone: str, now: datetime | None = None) -> Entry | None:
    """«вчера такси 20 тысяч», «+ 500 000 подработка». None, если суммы нет."""
    tz = ZoneInfo(timezone)
    today = (now or datetime.now(tz)).date()
    day = None
    if m := _DAY_WORD.search(text):
        day = today - timedelta(days=_DAYS[m[0].lower()])
        text = f"{text[:m.start()]} {text[m.end():]}"
    # Дата, только если без неё сумма всё равно есть: «кофе 25.12» это цена
    elif (m := _DATE.search(text)) and _parse(rest := f"{text[:m.start()]} {text[m.end():]}"):
        day, text = _day(m, today), rest
    income = bool(_INCOME.search(text))
    parsed = parse_expense(re.sub(r"^\s*\+", "", text))
    if not parsed:
        return None
    name, amount = parsed
    if income and name == NO_NAME:
        name = "Доход"
    return Entry(name, amount, "income" if income else "expense",
                 at_noon(day, tz) if day and day != today else None)
