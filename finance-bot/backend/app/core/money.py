import re
from decimal import ROUND_HALF_UP, Decimal

MAX_TIYIN = 10_000_000_000 * 100
NO_NAME = "Без названия"

_SEP = "[ \u00a0.,'’‘`]"
_MILLION = r"млн|лям\w*|миллион\w*|mln|million"
_THOUSAND = r"тысяч\w*|тыщ\w*|тыс|т|минг|ming|к|k"
_NUMBER = re.compile(
    rf"(?<![\d.,])(?P<num>\d{{1,3}}(?:{_SEP}\d{{3}})+(?!\d)(?:[.,]\d{{2}}(?!\d))?"
    r"|\d+(?:[.,]\d{1,2})?(?!\d))"
    rf"(?:\s*(?P<unit>{_MILLION}|{_THOUSAND})(?!\w)\.?)?"
    r"(?:\s*(?:сум\w*|сўм\w*|so['’‘`]m|som|sum|uzs)(?!\w))?",
    re.IGNORECASE,
)

_WORDS = {
    "полтора": Decimal("1.5"), "полторы": Decimal("1.5"), "пол": Decimal("0.5"),
    "один": 1, "одна": 1, "одну": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5,
    "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10, "одиннадцать": 11,
    "двенадцать": 12, "тринадцать": 13, "четырнадцать": 14, "пятнадцать": 15,
    "шестнадцать": 16, "семнадцать": 17, "восемнадцать": 18, "девятнадцать": 19,
    "двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50, "шестьдесят": 60,
    "семьдесят": 70, "восемьдесят": 80, "девяносто": 90, "сто": 100, "двести": 200,
    "триста": 300, "четыреста": 400, "пятьсот": 500, "шестьсот": 600, "семьсот": 700,
    "восемьсот": 800, "девятьсот": 900,
}
_ANY_WORD = "|".join(sorted(_WORDS, key=len, reverse=True))
# Числа словами читаем только перед «тысяч» и «миллионов», чтобы не портить названия
_SPELLED = re.compile(
    rf"(?<!\w)((?:(?:{_ANY_WORD})\s+)*(?:{_ANY_WORD}))\s*(?=(?:тысяч|тыщ|тыс|миллион|млн|лям))",
    re.IGNORECASE,
)


def _spelled_to_digits(match: re.Match) -> str:
    return f"{sum(Decimal(_WORDS[w]) for w in match[1].lower().split())} "


def _to_tiyin(num: str, unit: str | None) -> int:
    if re.match(rf"\d{{1,3}}{_SEP}\d{{3}}", num):
        tail = re.search(r"[.,](\d{2})$", num)
        whole = num[: tail.start()] if tail else num
        value = Decimal(re.sub(r"\D", "", whole) + (f".{tail[1]}" if tail else ""))
    else:
        value = Decimal(num.replace(",", "."))
    if unit:
        value *= 1_000_000 if re.fullmatch(_MILLION, unit, re.IGNORECASE) else 1000
    return int((value * 100).quantize(Decimal(1), ROUND_HALF_UP))


class SeveralAmounts(ValueError):
    """В одной строке несколько похожих на цену чисел: угадывать нельзя."""


def parse_expense(text: str) -> tuple[str, int] | None:
    """«такси 25 000» -> ("такси", 2500000 тийин). None, если суммы нет."""
    text = _SPELLED.sub(_spelled_to_digits, " ".join(text.split()))
    found: list[list] = []  # начало, конец, сумма, есть ли «тыс» или «млн»
    for m in _NUMBER.finditer(text):
        amount, unit = _to_tiyin(m["num"], m["unit"]), bool(m["unit"])
        last = found[-1] if found else None
        # «5 млн 200 тыс» это одна сумма
        if last and last[3] and amount < last[2] and not text[last[1] : m.start()].strip():
            last[1:3] = [m.end(), last[2] + amount]
        else:
            found.append([m.start(), m.end(), amount, unit])
    if not found:
        return None
    if sum(f[2] >= 1000 * 100 for f in found) > 1:
        raise SeveralAmounts
    # Сумма это самое большое число: в «кофе 2 25000» двойка это количество
    start, end, amount, _ = max(found, key=lambda f: f[2])
    if not 0 < amount <= MAX_TIYIN:
        return None
    name = " ".join((text[:start] + " " + text[end:]).split()).strip(" -:,.")
    return (name[:200] or NO_NAME), amount


def fmt(tiyin: int) -> str:
    sums, rest = divmod(abs(tiyin), 100)
    text = f"{sums:,}".replace(",", " ") + (f",{rest:02d}" if rest else "")
    return ("-" if tiyin < 0 else "") + text + " сум"
