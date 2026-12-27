"""Чтение фото чека на этом же компьютере. Фото никуда не отправляется и не сохраняется."""

import io
import os
import re
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

os.environ.setdefault("OMP_THREAD_LIMIT", "1")

import tesserocr
import zxingcpp
from PIL import Image, ImageOps, UnidentifiedImageError

from app.core.money import MAX_TIYIN
from app.core.receipt import ReceiptQr, parse_qr
from app.db.models import utcnow

TESSDATA = Path(__file__).resolve().parents[2] / "tessdata"
MAX_BYTES = 10 * 1024 * 1024
Image.MAX_IMAGE_PIXELS = 40_000_000
_busy = threading.Lock()  # распознавание тяжёлое: по одному чеку за раз


class BadPhoto(ValueError):
    pass


@dataclass
class Photo:
    shop: str = ""
    total_tiyin: int | None = None
    items: list[tuple[str, int]] = field(default_factory=list)
    happened_at: datetime | None = None
    qr: ReceiptQr | None = None

    @property
    def matches(self) -> bool:
        """Сумма товаров сошлась с итогом чека."""
        return bool(self.items) and sum(a for _, a in self.items) == self.total_tiyin


def read_photo(data: bytes) -> Photo:
    if len(data) > MAX_BYTES:
        raise BadPhoto("Фото больше 10 МБ")
    try:
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as source:
            source.draft("L", (2400, 2400))
            image = ImageOps.exif_transpose(source).convert("L")
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError,
            Image.DecompressionBombError):
        raise BadPhoto("Не получилось открыть фото") from None
    if min(image.size) < 100:
        raise BadPhoto("Фото слишком маленькое")
    image.thumbnail((2400, 3200))
    if not _busy.acquire(timeout=40):
        raise BadPhoto("Сейчас много чеков в очереди, попробуйте через минуту")
    try:
        codes = zxingcpp.read_barcodes(image, formats=zxingcpp.BarcodeFormat.QRCode)
        if image.width < 1200:
            image = image.resize((1200, image.height * 1200 // image.width), Image.LANCZOS)
        photo = _best_reading(ImageOps.autocontrast(image, cutoff=1))
    finally:
        _busy.release()
    photo.qr = next((qr for c in codes if (qr := parse_qr(c.text))), None)
    if photo.qr and photo.qr.happened_at:
        photo.happened_at = photo.qr.happened_at
    return photo


# Русские и латинские буквы похожи, поэтому читаем по-разному и сверяем суммы
_ATTEMPTS = (
    ("rus+uzb+eng", tesserocr.PSM.SINGLE_BLOCK),
    ("rus", tesserocr.PSM.SINGLE_BLOCK),
    ("uzb+eng", tesserocr.PSM.SINGLE_BLOCK),
    ("rus+uzb+eng", tesserocr.PSM.SINGLE_COLUMN),
)


def _best_reading(image: Image.Image) -> Photo:
    readings = []
    for lang, mode in _ATTEMPTS:
        photo = parse_text(_ocr(image, lang, mode))
        if photo.matches:
            return photo
        readings.append(photo)
    return max(readings, key=lambda p: (p.total_tiyin is not None, len(p.items)))


def _ocr(image: Image.Image, lang: str, mode: int) -> str:
    with tesserocr.PyTessBaseAPI(path=str(TESSDATA), lang=lang, psm=mode) as api:
        api.SetVariable("thresholding_method", "2")  # неровный свет и тени
        api.SetImage(image)
        api.Recognize(timeout=15_000)
        return api.GetUTF8Text()


_AMOUNT = re.compile(r"(?<![\d.,])(\d{1,3}(?:[ .,'’]\d{3})+|\d+)(?:[.,](\d{2}))?(?![\d.,]*\d)")
_TOTAL = re.compile(r"итог|\b[tт][oо][rгr][oо]\b|\b\w?ami\b|к оплате|всего|жами|jami|to['’‘`]?lov|total", re.IGNORECASE)
_NOT_TOTAL = re.compile(r"ндс|\b[hн][дdaа][cс]\b|qqs|ққс|скидк|chegirma|сдач|qaytim|бонус", re.IGNORECASE)
_NOISE = re.compile(
    r"ндс|\b[hн][дdaа][cс]\b|qqs|ққс|скидк|chegirma|сдач|qaytim|инн|stir|стир|касс|kassa|чек|chek|мхик|mxik|ikpu|икпу"
    r"|штрих|shtrix|тел[.:]|tel[.:]|адрес|manzil|налич|naqd|карт|karta|uzcard|humo|терминал"
    r"|дата|sana|время|vaqt|фм|фиск|fiskal|смена|smena|www|http|спасибо|rahmat|№|г\.\s|ул\.|ko['’]cha",
    re.IGNORECASE)
_DATE = re.compile(r"(\d{2})[./-](\d{2})[./-](20\d{2})(?:\D{1,4}(\d{2}):(\d{2}))?")
_ISO_DATE = re.compile(r"(20\d{2})[./-](\d{2})[./-](\d{2})(?:\D{1,4}(\d{2}):(\d{2}))?")
_COMPANY = re.compile(r"ооо|ип\b|чп\b|мчж|mchj|mchj|xk\b|ок\b|ao\b|ук\b|магазин|market|маркет",
                      re.IGNORECASE)


def _amounts(line: str) -> list[tuple[int, int, int]]:
    result = []
    for m in _AMOUNT.finditer(line):
        value = int(re.sub(r"\D", "", m[1])) * 100 + int(m[2] or 0)
        code = not m[2] and len(m[1]) > 7 and m[1].isdigit()  # ИНН или штрихкод
        if 0 < value <= MAX_TIYIN and not code:
            result.append((m.start(), m.end(), value))
    return result


def _letters(text: str) -> int:
    return sum(c.isalpha() for c in text)


def _clean(name: str) -> str:
    name = re.sub(r"^\W*(?:\w{1,3}\s+){0,2}\d{1,2}\s*[.)]\s+", "", name)  # номер строки
    name = re.sub(r"^\W*(?:\w\s+)?[0OОoо]{3}\s+", "", name)  # ООО
    name = re.sub(r"(?:\s+[^\W\d]{1,2})?\W*$", "", name) if re.search(
        r"\s(?:[^\W\d]|ee|ее)\W*$", name) else name  # мусор с края бумаги
    # «2 x 5 000 =» в конце названия
    name = re.sub(r"\s+\d+(?:[.,]\d+)?\s*(?:шт|dona|кг|kg)?\.?\s*[xх×*]\s*[\d .,]*=?\s*$", "", name,
                  flags=re.IGNORECASE)
    return " ".join(name.split()).strip(" .,:;=-—_|*\"'«»")[:200]


def parse_text(text: str) -> Photo:
    lines = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
    photo = Photo(happened_at=_find_date(text))

    first_total = len(lines)
    totals = []
    for i, line in enumerate(lines):
        if _TOTAL.search(line) and not _NOT_TOTAL.search(line):
            found = _amounts(line) or (_amounts(lines[i + 1]) if i + 1 < len(lines)
                                       and _letters(lines[i + 1]) < 3 else [])
            if found:
                totals.append(found[-1][2])
                first_total = min(first_total, i)
    photo.total_tiyin = max(totals, default=None)

    header = [line for line in lines[:6] if _letters(line) >= 4 and not _amounts(line)
              and not _NOISE.search(line)]
    company = [line for line in header if _COMPANY.search(line)]
    photo.shop = _clean((company or header or [""])[0])

    name = ""
    for line in lines[:first_total]:
        if _NOISE.search(line) or _DATE.search(line) or _ISO_DATE.search(line):
            continue
        amounts = _amounts(line)
        if not amounts or amounts[-1][2] < 100 * 100 or len(line) - amounts[-1][1] > 6:
            name = _clean(line) if _letters(line) >= 3 else name
            continue
        own = _clean(line[: amounts[-1][0]])
        title = own if _letters(own) >= 3 else name
        if title and amounts[-1][2] <= (photo.total_tiyin or MAX_TIYIN):
            photo.items.append((title, amounts[-1][2]))
            name = ""
    photo.items = photo.items[:100]
    return photo


def _find_date(text: str) -> datetime | None:
    if m := _DATE.search(text):
        day, month, year = int(m[1]), int(m[2]), int(m[3])
    elif m := _ISO_DATE.search(text):
        year, month, day = int(m[1]), int(m[2]), int(m[3])
    else:
        return None
    try:
        local = datetime(year, month, day, int(m[4] or 12), int(m[5] or 0),
                         tzinfo=ZoneInfo("Asia/Tashkent"))
    except ValueError:
        return None
    moment, now = local.astimezone(UTC).replace(tzinfo=None), utcnow()
    return moment if now - timedelta(days=3650) < moment < now + timedelta(days=1) else None
