"""Покупки из скриншота «Мои заказы» приложения Uzum Market. В аккаунт бот не входит."""

import io
import re
from dataclasses import dataclass, field
from datetime import date

import tesserocr
from PIL import Image, ImageOps, UnidentifiedImageError

from app.core.money import MAX_TIYIN
from app.core.ocr import TESSDATA, BadPhoto, _busy

_COST = re.compile(r"^\W*(?:стоимость|narx\w*|qiymat\w*|summa)\W+(\d[\d\s]*)\s*(?:сум|so.{0,2}m|sum)", re.IGNORECASE)
_COUNT = re.compile(r"^\W*(?:количество|miqdor\w*|soni)\W+(\d{1,3})\b", re.IGNORECASE)
_ORDER = re.compile(r"(?:заказ|buyurtma)\D{0,4}(\d{5,}(?:-\d+)?)", re.IGNORECASE)
_ATTR = re.compile(r"^[^:]{2,45}:\s*\S")
_DELIVERED = re.compile(r"выдан\s+покупател", re.IGNORECASE)
_BUTTON = re.compile(r"оставить|отзыв|показать|скрыть|оплатить|чек|sharh", re.IGNORECASE)
_MONTHS = ["январ", "феврал", "март", "апрел", "ма[яй]", "июн", "июл", "август", "сентябр", "октябр", "ноябр", "декабр"]
_DATE = re.compile(rf"\b(\d{{1,2}})\s+({'|'.join(_MONTHS)})\w*\s+(\d{{4}})", re.IGNORECASE)


@dataclass
class Item:
    name: str
    price_tiyin: int  # «Стоимость», как на скриншоте
    quantity: int = 1
    details: str = ""  # цвет и размер
    status: str = ""
    day: date | None = None
    order: str = ""
    each: bool | None = None  # цена за штуку? None — неизвестно, надо спросить
    unsure: bool = False  # два прочтения разошлись или товар виден не полностью

    @property
    def delivered(self) -> bool:
        return bool(_DELIVERED.search(self.status))

    @property
    def total_tiyin(self) -> int | None:
        if self.quantity == 1 or self.each is False:
            return self.price_tiyin
        return self.price_tiyin * self.quantity if self.each else None

    @property
    def full_name(self) -> str:
        return f"{self.name} ({self.details})"[:200] if self.details else self.name


@dataclass
class Screen:
    items: list[Item] = field(default_factory=list)
    hidden: list[str] = field(default_factory=list)  # заказы, где товары не раскрыты
    cut: int = 0  # товары, которые видны не целиком


@dataclass
class _Text:
    text: str
    left: float  # все размеры в долях ширины экрана
    top: float
    bottom: float


class NotOrders(ValueError):
    """Это не «Мои заказы»."""


def _read(image: Image.Image, width: int) -> list[_Text]:
    page = image.resize((width, image.height * width // image.width), Image.LANCZOS)
    level = tesserocr.RIL.TEXTLINE
    found = []
    with tesserocr.PyTessBaseAPI(path=str(TESSDATA), lang="rus+eng",
                                 psm=tesserocr.PSM.SPARSE_TEXT) as api:
        api.SetImage(page)
        api.Recognize(timeout=20_000)
        rows = api.GetIterator()
        for row in tesserocr.iterate_level(rows, level) if rows else ():
            box = row.BoundingBox(level)
            if box and row.Confidence(level) > 50 and (text := row.GetUTF8Text(level).strip()):
                found.append(_Text(" ".join(text.split()), box[0] / width, box[1] / width,
                                   box[3] / width))
    return sorted(found, key=lambda t: t.top)


def _day(text: str) -> date | None:
    if not (m := _DATE.search(text)):
        return None
    month = next(i for i, name in enumerate(_MONTHS, 1) if re.match(name, m[2], re.IGNORECASE))
    try:
        return date(int(m[3]), month, int(m[1]))
    except ValueError:
        return None


def parse(rows: list[_Text]) -> Screen:
    whole = "\n".join(r.text for r in rows)
    if not (re.search(r"мои заказы|buyurtmalarim", whole, re.IGNORECASE)
            or any(_COST.match(r.text) for r in rows) or _ORDER.search(whole)):
        if re.search(r"в корзину|savatga|без карты|с\s?картой uzum", whole, re.IGNORECASE):
            raise NotOrders("Это страница товара, а не покупка. Пришлите экран «Мои заказы».")
        raise NotOrders("")
    screen = Screen()
    heads = [r for r in rows if _ORDER.search(r.text)]
    used: set[int] = set()
    edge = 0.0  # низ предыдущего товара
    costs = [r for r in rows if _COST.match(r.text)]
    for cost in costs:
        column = [r for r in rows if abs(r.left - cost.left) < 0.03 and edge <= r.top < cost.top]
        head = next((h for h in reversed(heads) if h.top < cost.top), None)
        if head:
            column = [r for r in column if r.top > head.bottom]
        count = next((r for r in reversed(column) if _COUNT.match(r.text)), None)
        statuses = [r for r in rows if r.left > 0.6 and edge <= r.top < cost.top
                    and not _BUTTON.search(r.text) and re.search(r"[^\W\d]{4}", r.text)
                    and (not head or r.top > head.bottom)]
        price = int(re.sub(r"\D", "", _COST.match(cost.text)[1])) * 100
        status = statuses[-1] if statuses else None
        name, details = [], []
        for r in column:
            if r is count or (count and r.top > count.top) or (status and r.top < status.top - 0.02):
                continue
            (details if details or _ATTR.match(r.text) else name).append(r.text)
        edge = cost.bottom
        if not name or not count or not 0 < price <= MAX_TIYIN:
            screen.cut += 1
            continue
        item = Item(" ".join(name)[:200], price, int(_COUNT.match(count.text)[1]) or 1,
                    ", ".join(details), status.text if status else "", unsure=status is None)
        if head:
            used.add(id(head))
            item.order = _ORDER.search(head.text)[1]
            item.day = next((d for r in rows if head.top <= r.top < cost.top
                             and (d := _day(r.text))), None)
        screen.items.append(item)
    # Внизу мог поместиться только верх товара: статус есть, а цены уже нет
    if costs and any(r.top > edge and _DELIVERED.search(r.text) for r in rows):
        screen.cut += 1
    screen.hidden = [_ORDER.search(h.text)[1] for h in heads if id(h) not in used]
    return screen


def looks_like_screenshot(data: bytes) -> bool:
    """Скриншот телефона вытянутый, а фото чека обычно 3:4."""
    try:
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as image:
            return image.height >= image.width * 1.7
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return False


def read_orders(data: bytes) -> Screen:
    try:
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as source:
            image = ImageOps.exif_transpose(source).convert("L")
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise BadPhoto("Не получилось открыть картинку") from None
    if image.width < 300 or image.height > image.width * 12:
        raise BadPhoto("Скриншот слишком маленький или слишком длинный")
    if not _busy.acquire(timeout=60):
        raise BadPhoto("Сейчас много картинок в очереди, попробуйте через минуту")
    try:
        first = parse(_read(image, 1200))
        second = parse(_read(image, 1700)) if first.items else first
    finally:
        _busy.release()
    # Второе прочтение в другом размере: если цифры разошлись, просим проверить
    seen = {(i.price_tiyin, i.quantity) for i in second.items}
    for item in first.items:
        item.unsure |= (item.price_tiyin, item.quantity) not in seen
    if len(second.items) > len(first.items):
        first.cut += len(second.items) - len(first.items)
    return first
