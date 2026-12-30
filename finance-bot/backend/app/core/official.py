"""Электронный чек, который человек сам скачал в PDF со страницы ofd.soliq.uz.

Внутри PDF одна длинная картинка, разрезанная на страницы. Она чёткая, поэтому читаем её по
столбцам: название слева, количество в середине, цена справа.
"""

import io
import re
from datetime import datetime
from itertools import pairwise

import tesserocr
from PIL import Image
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from app.core.receipt import ReceiptQr, parse_qr

MAX_PAGES = 15
_MONEY = re.compile(r"^\d{1,3}(?:[,. ]?\d{3})*[.,]\d{2}$")
_DETAIL = re.compile(r"QQS|НДС|ҚҚС|Chegirma|Shtrix|MXIK|Markirovka|Komitent", re.IGNORECASE)
_FIRMS = {"ANGLESEY FOOD": "Korzinka"}  # в чеке юридическое название, а не вывеска
_QUANTITY = r"\d{1,6}(?:[.,]\d{1,4})?"
_TO_DIGITS = str.maketrans("OQDILZSB", "00011258")
_TO_LETTERS = str.maketrans("0125", "OIZS")
_THIN = 4  # линия, а не строка текста


class NotReceipt(ValueError):
    pass


def open_pdf(data: bytes) -> Image.Image:
    """Страницы PDF одной картинкой, без пустых полей."""
    pages = []
    try:
        reader = PdfReader(io.BytesIO(data))
        if len(reader.pages) > MAX_PAGES:
            raise NotReceipt("В этом PDF слишком много страниц для чека.")
        for page in reader.pages:
            # Картинки в файле общие для всех страниц: берём ту, что нарисована на этой
            drawn = re.search(rb"/(\S+)\s+Do\b", page.get_contents().get_data())
            pages.append(page.images["/" + drawn[1].decode()].image.convert("L"))
    except NotReceipt:
        raise
    except (PyPdfError, OSError, ValueError, KeyError, TypeError, AttributeError,
            NotImplementedError, Image.DecompressionBombError):
        raise NotReceipt("Не получилось открыть PDF.") from None
    if not pages or len({p.width for p in pages}) > 1 or not 400 <= pages[0].width <= 4000:
        raise NotReceipt("Это не чек с сайта ofd.soliq.uz.")
    whole = Image.new("L", (pages[0].width, sum(p.height for p in pages)), 255)
    y = 0
    for page in pages:
        whole.paste(page, (0, y))
        y += page.height
    return whole


def _bands(image: Image.Image) -> list[tuple[int, int]]:
    """Полосы с текстом: верх и низ каждой строки."""
    ink = image.point(lambda p: 255 if p < 225 else 0).getprojection()[1]
    bands: list[list[int]] = []
    for y, dark in enumerate(ink):
        if dark and bands and y - bands[-1][1] <= 2:
            bands[-1][1] = y
        elif dark:
            bands.append([y, y])
    return [(a, b + 1) for a, b in bands]


class _Reader:
    def __init__(self, image: Image.Image):
        self.image = image
        path = _tessdata()
        self.text_api = tesserocr.PyTessBaseAPI(path=path, lang="uzb+rus+eng")
        self.digit_api = tesserocr.PyTessBaseAPI(path=path, lang="eng")
        self.digit_api.SetVariable("tessedit_char_whitelist", "0123456789.,/ ")
        self.code_api = tesserocr.PyTessBaseAPI(path=path, lang="eng")
        self.code_api.SetVariable("tessedit_char_whitelist", "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")

    def close(self) -> None:
        self.text_api.End()
        self.digit_api.End()
        self.code_api.End()

    def line(self, box: tuple[int, int, int, int], api,
             mode: int = tesserocr.PSM.SINGLE_LINE) -> str:
        """Одна строка, обрезанная вплотную: иначе одиночная «1» теряется."""
        part = self.image.crop(box)
        ink = part.point(lambda p: 255 if p < 225 else 0).getbbox()
        if not ink:
            return ""
        part = part.crop((max(0, ink[0] - 2), max(0, ink[1] - 2), ink[2] + 2, ink[3] + 2))
        part = part.resize((max(1, part.width * 40 // part.height), 40), Image.LANCZOS)
        page = Image.new("L", (part.width + 60, 100), 255)
        page.paste(part, (30, 30))
        api.SetPageSegMode(mode)
        api.SetImage(page)
        return api.GetUTF8Text().strip()

    def quantity(self, box: tuple[int, int, int, int]) -> str:
        text = self.line(box, self.digit_api)
        if not re.fullmatch(_QUANTITY, text):
            text = self.line(box, self.digit_api, tesserocr.PSM.SINGLE_WORD)
            # Точку этот режим теряет («1.01» как «101»), поэтому верим только одной цифре
            text = text if re.fullmatch(r"\d", text) else ""
        return text

    def kassa(self, bottom: int) -> str:
        """Номер кассы: по столбцу шапки ищем строку вида UZ123456789012."""
        for a, b in _bands(self.image.crop((0, 0, self.image.width, bottom))):
            for mode in (tesserocr.PSM.SINGLE_LINE, tesserocr.PSM.SINGLE_WORD, tesserocr.PSM.RAW_LINE):
                text = self.line((0, a, self.image.width, b), self.code_api, mode).replace(" ", "")
                # В первых двух местах только буквы, дальше только цифры
                text = text[:2].translate(_TO_LETTERS) + text[2:].translate(_TO_DIGITS)
                if re.fullmatch(r"[A-Z]{2}\d{12}", text):
                    return text
        return ""

    def read(self, box: tuple[int, int, int, int], digits: bool = False,
             mode: int = tesserocr.PSM.SINGLE_BLOCK) -> str:
        part = self.image.crop(box)
        part = part.resize((part.width * 2, part.height * 2), Image.LANCZOS)
        page = Image.new("L", (part.width + 40, part.height + 40), 255)
        page.paste(part, (20, 20))
        api = self.digit_api if digits else self.text_api
        api.SetPageSegMode(mode)
        api.SetImage(page)
        api.Recognize(timeout=15_000)
        return api.GetUTF8Text().strip()


def _tessdata() -> str:
    from app.core.ocr import TESSDATA
    return str(TESSDATA)


def _tiyin(text: str) -> int:
    digits = re.sub(r"\D", "", text)
    return int(digits)


def read_official(data: bytes):
    from app.core.ocr import Line, Photo, find_payment

    image = open_pdf(data)
    width = image.width
    left, middle, right = int(width * 0.48), int(width * 0.52), int(width * 0.66)
    reader = _Reader(image)
    try:
        # Тонкие линии на всю ширину отделяют шапку и товары друг от друга
        lines = [b for b in _bands(image.crop((middle, 0, right, image.height)))
                 if b[1] - b[0] <= _THIN]
        if not lines:
            raise NotReceipt("Это не чек с сайта ofd.soliq.uz.")
        head = reader.read((0, 0, width, lines[0][0]))
        if re.search(r"qaytar|возврат", head, re.IGNORECASE):
            raise NotReceipt("Это чек возврата, а не покупки. Возвраты я пока не записываю.")
        items = []
        for (_, top), (bottom, _) in pairwise(lines):
            if item := _item(reader, top, bottom, (left, middle, right, width)):
                items.append(Line(*item))
            elif len(_bands(image.crop((0, top, left, bottom)))) > 2:
                # Количество или цена не прочитались: товар не теряем, спросим у человека
                name = " ".join(reader.read((0, top, left, bottom)).splitlines()[:1])
                items.append(Line(name[:200] or f"Товар №{len(items) + 1}", 0, doubt="price"))
        kassa = reader.kassa(lines[0][0])
        foot = reader.read((0, lines[-1][1], width, min(image.height, lines[-1][1] + width // 3)))
    finally:
        reader.close()
    total = re.search(r"(?:jami to.{0,2}lov|жами|итого|всего)\D{0,12}([\d][\d,. ]*[.,]\d{2})\b", foot,
                      re.IGNORECASE)
    qr = _key(head, kassa)
    if not items and not total:
        raise NotReceipt("Не нашёл в этом PDF товаров и итога.")
    return Photo(shop=_firm(head), total_tiyin=_tiyin(total[1]) if total else None, items=items,
                 happened_at=qr and qr.happened_at, qr=qr,
                 payment=find_payment(foot.splitlines()))


def _item(reader: _Reader, top: int, bottom: int, columns) -> tuple[str, int, float, int] | None:
    left, middle, right, width = columns
    image = reader.image
    for a, b in _bands(image.crop((middle, top, right, bottom))):
        a, b = top + a - 4, top + b + 4
        quantity = reader.quantity((middle, a, right, b))
        price = reader.read((right, a - 4, width, b + 4), True, tesserocr.PSM.SINGLE_LINE)
        if quantity and _MONEY.match(price):
            break
    else:
        return None
    # Название: строки слева до первой служебной строки («QQS qiymati»)
    end = b
    for c, d in _bands(image.crop((0, top, left, bottom))):
        if d - c < 8:
            continue
        if top + c > a - 40 and _DETAIL.search(
                reader.read((0, top + c - 3, left, top + d + 3), mode=tesserocr.PSM.SINGLE_LINE)):
            break
        end = max(end, top + d + 3)
    name = " ".join(reader.read((0, top, left, end)).split())
    name = re.sub(r"\b(\d{1,2}00)9\b", r"\1g", name)  # «900g» читается как «9009»
    details = reader.read((right, end, width, bottom), True) if bottom - end > 10 else ""
    discount = 0
    if m := re.search(r"^\s*(\d[\d.,]*)\s*/\s*(\d[\d.,]*)\s*$", details, re.MULTILINE):
        discount = sum(round(float(x.replace(",", "") or 0) * 100) for x in m.groups())
    amount = _tiyin(price)
    if discount >= amount:
        discount = 0
    return name[:200] or "Товар", amount - discount, float(quantity.replace(",", ".")) or 1, discount


def _firm(head: str) -> str:
    text = " ".join(head.split())
    for legal, shop in _FIRMS.items():
        if legal in text.upper():
            return shop
    m = re.search(r"[\"«“”„']+\s*([^\"«»“”]{2,80}?)\s*[\"»“”]", text)
    return m[1] if m else "Чек"


def _key(head: str, kassa: str) -> ReceiptQr | None:
    """Касса, номер и время чека: по ним узнаём тот же чек, отсканированный через QR."""
    number = re.search(r"(?:raqami|чека|рақами)\D{0,3}(\d{1,12})\b", head, re.IGNORECASE)
    when = re.search(r"\b(\d\d)\.(\d\d)\.(\d{4})\s+(\d\d):(\d\d):(\d\d)\b", head)
    if not (kassa and number and when):
        return None
    day, month, year, *clock = when.groups()
    try:
        moment = datetime(*map(int, (year, month, day, *clock)))
    except ValueError:
        return None
    return parse_qr(f"https://ofd.soliq.uz/check?t={kassa}&r={number[1]}&c={moment:%Y%m%d%H%M%S}")
