"""Платежи со скриншотов Payme: история, открытый платёж и квитанция.

Доход от расхода отличаем по двум признакам: минусу и зелёному цвету суммы. Если они
спорят или сумма прочиталась не целиком, бот спрашивает, а не угадывает.
"""

import io
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from PIL import Image, ImageOps, ImageStat, UnidentifiedImageError
from sqlalchemy import select

from app.core import service
from app.core.categories import guess_category
from app.core.money import MAX_TIYIN
from app.core.ocr import BadPhoto, _busy
from app.core.orders import _MONTHS, _read, _Text
from app.db.models import Transaction

SOURCE = "payme"
_SUM = r"\s*(?:сум|cym|cум|so.?m|sum)\W*$"
# Строка целиком: в «-БО 300 сум» нельзя взять только 300
_AMOUNT = re.compile(rf"^([-−–—~+]?)\s*(\d[\d\s]*?)(?:[.,](\d{{2}}))?{_SUM}", re.IGNORECASE)
_MONEY = re.compile(_SUM, re.IGNORECASE)
_TIME = re.compile(r"^(\d{1,2})[:.](\d{2})$")
_DAY = re.compile(rf"(\d{{1,2}})\s+({'|'.join(_MONTHS)})\w*(?:\s+(\d{{4}}))?(?:\D+(\d{{1,2}})[:.](\d{{2}}))?",
                  re.IGNORECASE)
_STAMP = re.compile(r"(\d{2})[./](\d{2})[./](\d{4})\D{1,3}(\d{2}):(\d{2})")
_BAD = re.compile(r"отмен|ошибк|отклон|возврат|не\s*(?:выполн|оплач|прош|удал)|ожида|в обработке", re.IGNORECASE)
_TRANSFER = re.compile(r"перевод|пополнени", re.IGNORECASE)
_KINDS = {"food": "еда продукт супермаркет кафе ресторан фастфуд", "transport": "транспорт такси авто азс топлив",
          "clothes": "одежд обув", "comm": "связь интернет мобильн коммунал телефон", "study": "образован учеб учёб",
          "fun": "развлечен игр кино подписк"}


_CYR, _LAT = "АВСЕНКМОРТХУасеорхук", "ABCEHKMOPTXYaceopxyk"
_ONLY_CYR = re.compile(rf"[^\W\d_a-zA-Z{_CYR}]")


def _one_alphabet(name: str) -> str:
    """«OMEGA МАХ», где второе слово прочиталось русскими буквами, пишем латиницей."""
    latin = re.search(r"[a-zA-Z]", name) and not _ONLY_CYR.search(name)
    return name.translate(str.maketrans(_CYR, _LAT)) if latin else name


class NotPayments(ValueError):
    """Это не экран Payme."""


@dataclass
class Payment:
    name: str
    amount_tiyin: int  # 0 — не прочиталась
    direction: str | None  # None — непонятно, доход это или расход
    at: datetime | None  # местное время
    kind: str = ""  # категория из Payme
    status: str = ""  # только если платёж не прошёл
    timed: bool = True  # известно ли время, а не только день
    top: float = 0  # место на экране

    def __post_init__(self) -> None:
        self.name = _one_alphabet(self.name)

    @property
    def ask(self) -> str:
        """Почему нельзя записать без вопроса."""
        if self.status:
            return f"статус «{self.status}»"
        if _TRANSFER.search(self.kind):
            return "перевод: он может быть между своими картами или долгом"
        if "uzum" in self.name.lower():
            return "покупка в Uzum: её могли уже записать со скриншота заказов"
        return ""

    @property
    def category(self) -> str:
        code = guess_category(self.name)
        if code != "other":
            return code
        kind = self.kind.lower()
        return next((c for c, words in _KINDS.items() if any(w in kind for w in words.split())), "other")


@dataclass
class Payments:
    items: list[Payment] = field(default_factory=list)
    cut: int = 0


def _tiyin(text: str) -> tuple[int, bool]:
    """Сумма и есть ли минус. 0, если строка прочиталась не целиком."""
    m = _AMOUNT.match(text)
    if not m:
        return 0, False
    value = int(re.sub(r"\D", "", m[2])) * 100 + int(m[3] or 0)
    return (value if value <= MAX_TIYIN else 0), m[1] not in ("", "+")


def _when(m: re.Match, today: date) -> datetime | None:
    """Года на экране нет: берём последнюю такую дату, которая уже наступила."""
    month = next(i for i, name in enumerate(_MONTHS, 1) if re.match(name, m[2], re.IGNORECASE))
    try:
        day = date(int(m[3] or today.year), month, int(m[1]))
        if not m[3] and day > today:
            day = day.replace(year=today.year - 1)
        clock = time(int(m[4]), int(m[5])) if m[4] else time()
    except ValueError:
        return None
    return datetime.combine(day, clock) if day <= today else None


def _direction(minus: bool, green: bool) -> str | None:
    return None if minus == green else "income" if green else "expense"


def _history(rows: list[_Text], today: date, green: Callable[[_Text], bool]) -> Payments:
    found = Payments()
    times = [r for r in rows if r.left > 0.78 and _TIME.match(r.text)]
    # Строка поиска и меню лежат поверх списка: всё, что под ними, видно не полностью
    bottom = next((r.top for r in rows if "найти транзакц" in r.text.lower()), None)
    if bottom is None:
        bottom = next((r.top - 0.1 for r in rows if "мониторинг" in r.text.lower()), 99)
    found.cut += any(t.top >= bottom for t in times)
    times = [t for t in times if t.top < bottom]
    heads = []
    for r in rows:
        if r.left < 0.12 and r.top < bottom:
            if m := _DAY.search(r.text):
                heads.append((r.top, _when(m, today)))
            elif word := re.match(r"(сегодня|вчера)\b", r.text, re.IGNORECASE):
                ago = timedelta(days=word[1].lower() == "вчера")
                heads.append((r.top, datetime.combine(today - ago, time())))
    for i, clock in enumerate(times):
        start = clock.top - 0.03
        end = min([bottom, *(t.top - 0.03 for t in times[i + 1:i + 2]),
                   *(top for top, _ in heads if top > clock.top)])
        column = [r for r in rows if 0.17 < r.left < 0.3 and start <= r.top < end]
        money = next((r for r in column if _MONEY.search(r.text)), None)
        words = [r.text for r in column if r is not money and (not money or r.top < money.top)]
        if not money or not words:
            found.cut += 1
            continue
        amount, minus = _tiyin(money.text)
        h, m = map(int, _TIME.match(clock.text).groups())
        day = next((d for top, d in reversed(heads) if top < clock.top), None)
        kind = words[-1] if len(words) > 1 else ""
        found.items.append(Payment(
            " ".join(words[:-1] or words)[:200], amount, _direction(minus, green(money)),
            day.replace(hour=h, minute=m) if day and h < 24 and m < 60 else None, kind,
            kind if _BAD.search(kind) else "", top=clock.top))
    return found


def _receipt(rows: list[_Text]) -> Payments:
    def value(label: str) -> str:
        left = next((r for r in rows if re.match(label, r.text, re.IGNORECASE)), None)
        return next((r.text for r in rows if left and r.left > 0.45
                     and abs(r.top - left.top) < 0.025), "")

    def below(label: str) -> str:
        i = next((i for i, r in enumerate(rows) if re.match(label, r.text, re.IGNORECASE)), None)
        text = next((r.text for r in rows[i + 1:] if r.left < 0.12), "") if i is not None else ""
        name = re.sub(r"^[*\d\s]+", "", text).strip(" -–·.")  # номер карты не сохраняем
        return name + "." if name and text.endswith(".") else name

    top = next(r.top for r in rows if r.text.lower().startswith("квитанц"))
    title = next((r.text for r in rows if r.top > top + 0.05 and len(r.text) > 3
                  and not _STAMP.search(r.text)), "")
    stamp = next((m for r in rows if (m := _STAMP.search(value("время оплат") or r.text))), None)
    amount, _ = _tiyin(value("итого") or value("сумма платеж") or value("сумма перевод"))
    status = value("статус")
    try:
        at = stamp and datetime(int(stamp[3]), int(stamp[2]), int(stamp[1]), int(stamp[4]), int(stamp[5]))
    except ValueError:
        at = None
    direction, kind = "expense", ""
    if _TRANSFER.search(title):
        kind = "Перевод"
        direction = ("income" if re.search(r"получен|зачислен", status, re.IGNORECASE) else
                     "expense" if re.search(r"отправлен", status, re.IGNORECASE) else None)
        title = below("карта отправител") if direction == "income" else below("карта получател")
    return Payments([Payment(title[:200] or "Перевод", amount, direction, at, kind,
                             status if _BAD.search(status) else "")])


def _opened(rows: list[_Text], today: date) -> Payments:
    head = next((r for r in rows if r.top > 0.12 and r.left < 0.12 and _DAY.search(r.text)), None)
    start = head.bottom if head else 0.12
    money = next((r for r in rows if r.left < 0.12 and r.top > start and _MONEY.search(r.text)), None)
    if not money:
        raise NotPayments
    words = [r.text for r in rows if r.left < 0.12 and start < r.top < money.top and len(r.text) > 2]
    status = next((w for w in words if _BAD.search(w)), "")
    name = " ".join(w for w in words if w != status and not re.match(r"оплачено|выполнен", w, re.IGNORECASE))
    amount, minus = _tiyin(money.text)
    minus = minus or money.text[0] in "-−–—"
    whole = " ".join(r.text for r in rows).lower()
    after = [r.text for r in rows if r.left < 0.12 and r.top > money.top]
    i = next((i for i, t in enumerate(after) if t.lower().startswith("отслеживать")), None)
    kind = after[i + 1] if i is not None and i + 1 < len(after) else ""
    m = head and _DAY.search(head.text)
    return Payments([Payment(name[:200] or "Платёж", amount, _direction(minus, "в ответ" in whole),
                             _when(m, today) if m else None, kind, status, bool(m and m[4]))])


def parse(rows: list[_Text], today: date, green: Callable[[_Text], bool]) -> Payments:
    texts = [r.text.lower() for r in rows]
    if any("история транзакц" in t or "найти транзакц" in t for t in texts):
        return _history(rows, today, green)
    receipt = any(t.startswith("квитанц") for t in texts)
    if receipt and any(re.match(r"номер квитанц|сумма платеж|сумма перевод", t) for t in texts):
        return _receipt(rows)
    if receipt and any(t.startswith(("с карты", "на карту", "отслеживать")) for t in texts):
        return _opened(rows, today)
    raise NotPayments


def _is_green(image: Image.Image, row: _Text) -> bool:
    w = image.width
    box = (int(row.left * w), int(row.top * w), int(min(1, row.left + 0.3) * w), int(row.bottom * w) + 1)
    crop = image.crop(box)
    crop.thumbnail((200, 60))
    pixels = list(zip(*(band.getdata() for band in crop.split()), strict=True))
    back = pixels[0]
    ink = [p for p in pixels if sum(abs(a - b) for a, b in zip(p, back, strict=True)) > 150]
    return bool(ink) and sum(g > r + 35 and g > b + 20 for r, g, b in ink) > len(ink) / 2


def same_payment(a: Payment, b: Payment) -> bool:
    return bool(a.amount_tiyin == b.amount_tiyin and a.at and b.at and a.at == b.at
                and (not a.direction or not b.direction or a.direction == b.direction)
                and service.similar(a.name, b.name) >= 0.6)


def read_payments(data: bytes, today: date) -> Payments:
    try:
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as source:
            color = ImageOps.exif_transpose(source).convert("RGB")
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise BadPhoto("Не получилось открыть картинку") from None
    if color.width < 300 or color.height > color.width * 12:
        raise BadPhoto("Скриншот слишком маленький или слишком длинный")
    gray = color.convert("L")
    if ImageStat.Stat(gray).mean[0] < 110:  # тёмная тема
        gray = ImageOps.invert(gray)
    if not _busy.acquire(timeout=60):
        raise BadPhoto("Сейчас много картинок в очереди, попробуйте через минуту")
    try:
        parts = []
        for width in (1200, 900, 1500):
            try:
                parts.append(parse(_read(gray, width), today, lambda r: _is_green(color, r)))
            except NotPayments:
                pass
    finally:
        _busy.release()
    if not parts:
        raise NotPayments
    return merge(parts)


def _vote(values: list):
    """То, что совпало хотя бы в двух прочтениях, иначе None."""
    best = max(values, key=values.count, default=None)
    return best if values.count(best) >= 2 else None


def merge(parts: list[Payments]) -> Payments:
    """Экран читаем трижды в разном размере. Одна и та же строка стоит на том же месте."""
    groups: list[list[Payment]] = []
    for p in (p for part in parts for p in part.items):
        group = next((g for g in groups if abs(g[0].top - p.top) < 0.08), None)
        if group:
            group.append(p)
        else:
            groups.append([p])
    result = Payments(cut=min(p.cut for p in parts))
    for g in sorted(groups, key=lambda g: g[0].top):
        amount = _vote([p.amount_tiyin for p in g if p.amount_tiyin]) or 0
        p = next((p for p in g if p.amount_tiyin == amount), g[0])
        p.amount_tiyin = amount
        if at := _vote([q.at for q in g if q.at]):
            p.at = at
        elif day := _vote([q.at.date() for q in g if q.at]):
            p.at, p.timed = datetime.combine(day, time(12)), False
        else:
            p.at = None
        ways = {q.direction for q in g if q.direction}
        p.direction = ways.pop() if len(ways) == 1 else None
        p.name = _vote([q.name for q in g]) or p.name
        p.kind = _vote([q.kind for q in g]) or p.kind
        p.status = next((q.status for q in g if q.status), "")
        result.items.append(p)
    return result


# --- запись ---

def find_saved(s, user, p: Payment) -> Transaction | None:
    """Этот платёж уже записан со скриншота, из чека или вручную."""
    if not p.at or not p.amount_tiyin:
        return None
    at = p.at.replace(tzinfo=ZoneInfo(user.timezone)).astimezone(UTC).replace(tzinfo=None)
    day = timedelta(days=1)
    for t in s.scalars(select(Transaction).where(
            Transaction.user_id == user.id, Transaction.amount_tiyin == p.amount_tiyin,
            Transaction.direction == (p.direction or "expense"),
            Transaction.happened_at.between(at - day, at + day)).order_by(Transaction.id.desc())):
        if t.source != SOURCE:
            return t
        same_time = t.happened_at.replace(second=0) == at if p.timed else \
            service.local_time(user, t.happened_at).date() == p.at.date()
        if same_time and service.similar(t.merchant, p.name) >= 0.6:
            return t
    return None


def save(s, user, payments: list[Payment]) -> list[Transaction]:
    saved = []
    for p in payments:
        at = p.at.replace(tzinfo=ZoneInfo(user.timezone)).astimezone(UTC).replace(tzinfo=None)
        rule = service.category_for(s, user, p.name)
        saved.append(Transaction(
            user_id=user.id, merchant=p.name, amount_tiyin=p.amount_tiyin, direction=p.direction,
            category="income" if p.direction == "income" else rule if rule != "other" else p.category,
            source=SOURCE, happened_at=at))
    s.add_all(saved)
    s.commit()
    return saved
