"""Чтение фото чека на этом же компьютере. Фото никуда не отправляется и не сохраняется."""

import io
import os
import re
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path
from typing import NamedTuple
from zoneinfo import ZoneInfo

os.environ.setdefault("OMP_THREAD_LIMIT", "1")

import tesserocr
import zxingcpp
from PIL import Image, ImageOps, UnidentifiedImageError

from app.core.money import MAX_TIYIN
from app.core.receipt import ReceiptQr, parse_qr
from app.core.scan import overview, prepare, prepare_quick, text_area, text_lines, zoom
from app.db.models import utcnow

TESSDATA = Path(__file__).resolve().parents[2] / "tessdata"
MAX_BYTES = 10 * 1024 * 1024
Image.MAX_IMAGE_PIXELS = 40_000_000
_busy = threading.Lock()  # распознавание тяжёлое: по одному чеку за раз


class BadPhoto(ValueError):
    pass


class Line(NamedTuple):
    """Товар в чеке. total_tiyin за всё количество, quantity в штуках или килограммах."""

    name: str
    total_tiyin: int
    quantity: float = 1


@dataclass
class Photo:
    shop: str = ""
    total_tiyin: int | None = None
    items: list[Line] = field(default_factory=list)
    happened_at: datetime | None = None
    qr: ReceiptQr | None = None
    guessed: str = ""  # товар, цену которого пришлось вычислить из итога
    # Возможные суммы строк (с количеством) и итога: цифры на фото легко спутать
    options: list[dict[int, float]] = field(default_factory=list, repr=False)
    totals: list[int] = field(default_factory=list, repr=False)
    starts: list[int] = field(default_factory=list, repr=False)  # строки «1. Хлеб»
    end: int | None = field(default=None, repr=False)  # строка итога
    places: list[float] = field(default_factory=list, repr=False)  # строка или высота товара

    @property
    def matches(self) -> bool:
        """Сумма товаров сошлась с итогом чека."""
        return bool(self.items) and not self.guessed and sum(i.total_tiyin for i in self.items) == self.total_tiyin


def read_photo(data: bytes) -> Photo:
    if len(data) > MAX_BYTES:
        raise BadPhoto("Фото больше 10 МБ")
    if data[:1024].lstrip().startswith(b"%PDF"):
        return _read_pdf(data)
    try:
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as source:
            image = ImageOps.exif_transpose(source).convert("L")
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError,
            Image.DecompressionBombError):
        raise BadPhoto("Не получилось открыть фото") from None
    if min(image.size) < 100:
        raise BadPhoto("Фото слишком маленькое")
    image.thumbnail((4000, 4000))
    if not _busy.acquire(timeout=60):
        raise BadPhoto("Сейчас много чеков в очереди, попробуйте через минуту")
    try:
        codes = zxingcpp.read_barcodes(image, formats=zxingcpp.BarcodeFormat.QRCode)
        photo = _best_reading(image)
    finally:
        _busy.release()
    photo.qr = next((qr for c in codes if (qr := parse_qr(c.text))), None)
    if photo.qr and photo.qr.happened_at:
        photo.happened_at = photo.qr.happened_at
    return photo


def _read_pdf(data: bytes) -> Photo:
    from app.core.official import NotReceipt, read_official

    if not _busy.acquire(timeout=60):
        raise BadPhoto("Сейчас много чеков в очереди, попробуйте через минуту")
    try:
        return read_official(data)
    except NotReceipt as error:
        raise BadPhoto(str(error)) from None
    finally:
        _busy.release()


# Русские и латинские буквы похожи, поэтому каждый чек читаем в обоих вариантах.
# По служебным словам понятно, на каком языке чек; цифры точнее в латинском варианте.
_SCRIPTS = {
    "rus": re.compile(r"итого|ндс|карта|спасибо|инн|ташкент|касс|наличн|мхик|всего", re.IGNORECASE),
    "uzb+eng": re.compile(r"jami|qqs|karta|stir|toshkent|rahmat|sh\.j|naqd|to.?lov|kassa",
                          re.IGNORECASE),
}


Box = tuple[int, int, int, int]
Row = list[tuple[str, float, Box]]  # слово, уверенность, место


@dataclass
class Reading:
    lang: str
    rows: list[Row]
    text: str = ""
    photo: Photo | None = None

    def __post_init__(self):
        if self.photo is None:
            # Пустых строк быть не должно: номер строки текста — это номер в rows
            self.rows = [row for row in self.rows if _join(row).strip()]
            self.text = "\n".join(_join(row) for row in self.rows)
            self.photo = parse_text(self.text)
            self.photo.places = [(self.rows[int(i)][0][2][1] + self.rows[int(i)][0][2][3]) / 2
                                 for i in self.photo.places]

    @property
    def words(self) -> Row:
        return [word for row in self.rows for word in row]


def _best_reading(image: Image.Image) -> Photo:
    photos = [_read_quick(image)]
    if photos[0].matches:
        return photos[0]
    part = _only_receipt(image)
    photos.append(_read_page(prepare(part)))
    if not (photos[1].total_tiyin and photos[1].items) and part.size != image.size:
        # Нет итога или товаров: возможно, отрезали лишнее. Читаем весь кадр
        photos.append(_read_page(prepare(image)))

    def quality(p: Photo) -> tuple:
        miss = abs(sum(i.total_tiyin for i in p.items) - p.total_tiyin) if p.total_tiyin else 0
        return (p.matches, bool(p.guessed), bool(p.total_tiyin and p.items),
                -miss / (p.total_tiyin or 1), len(p.items))
    return max(photos, key=quality)


def _script(readings: list[Reading]) -> str:
    """Язык чека: по служебным словам, а если их нет, по уверенности чтения."""
    return max(readings, key=lambda r: (
        len({m.lower() for m in _SCRIPTS[r.lang].findall(r.text)}),
        sum(w[1] for w in r.words))).lang


def _read_quick(image: Image.Image) -> Photo:
    def read(page: Image.Image) -> list[Reading]:
        with ThreadPoolExecutor(2) as pool:
            latin, russian = pool.map(lambda lang: Reading(lang, _inside(
                _words(page, lang, tesserocr.PSM.SINGLE_BLOCK))), ("uzb+eng", "rus"))
        return [_mix(russian, latin), russian, latin]

    page = prepare_quick(image)
    readings = read(page)
    script = _script(readings[1:])
    if script != "rus":
        readings = readings[1:]
    photo = _combine(readings, script)
    sure = [box for r in readings if r.lang == script for text, conf, box in r.words
            if conf > 75 and len(text) > 2]
    if photo.matches or len(sure) <= 5:
        return photo
    closer = read(zoom(page, _bounds(sure)))
    second = _combine(closer if script == "rus" else closer[1:], script)
    return second if second.matches or not photo.total_tiyin else photo


def _read_page(page: Image.Image) -> Photo:
    lines = text_lines(page)
    latin = _read(page, "uzb+eng", lines)
    # Ниже итога бонусы и данные терминала: второй раз их не читаем
    end = next((row[0][2][3] for row in latin.rows if _TOTAL.search(_join(row))
                and _amounts(_join(row)) and not _NOT_TOTAL.search(_join(row))), page.height)
    page = page.crop((0, 0, page.width, min(page.height, end + (end - latin.rows[0][0][2][1]) // 4)
                      if latin.rows else page.height))
    lines = [line for line in lines if line[1] <= page.height]
    with ThreadPoolExecutor(2) as pool:
        russian, second, again = pool.map(
            lambda how: _read(page, *how),
            (("rus", lines), ("uzb+eng", lines, 36, 0),
             ("uzb+eng", text_lines(page, 0.02, 0.6), 40, 1)))
    readings = [russian, latin, second]
    script = _script(readings)
    if script == "rus":
        readings.insert(0, _mix(russian, latin))
    else:
        # Те же строки в другом размере: ошибки будут в других буквах
        readings = [_russian_words(r, russian) for r in (latin, second, again)]
        readings += [latin, second, russian]
    photo = _combine(readings, script)
    if photo.matches:
        return photo
    # Цена часто напечатана на полстроки ниже названия: колонку сумм читаем отдельно
    if any(r.photo.starts for r in readings):
        prices = _slide_prices(page, lines)
        extra = [_with_prices(r, prices) for r in readings if r.photo.starts]
    else:
        left = page.width * 2 // 3
        column = _read(page.crop((left, 0, page.width, page.height)), "uzb+eng", None)
        extra = [_with_column(r, column, left) for r in readings[:3] if r.lang != "rus"]
    photo = _combine(extra + readings, script)
    if photo.matches or (photo.guessed and photo.total_tiyin):
        return photo
    # Последняя попытка: Tesseract сам ищет строки
    blocks = [Reading("uzb+eng", _inside(_words(page, "uzb+eng", tesserocr.PSM.SINGLE_BLOCK)))]
    if script == "rus":
        blocks.append(Reading("rus", _inside(_words(page, "rus", tesserocr.PSM.SINGLE_BLOCK))))
        blocks.insert(0, _mix(blocks[1], blocks[0]))
    return _combine(extra + readings + blocks, script)


def _russian_words(latin: Reading, russian: Reading) -> Reading:
    """В узбекском чеке бывают русские слова: берём их там, где латиница прочиталась неуверенно."""
    rows = []
    for row in latin.rows:
        words = []
        for word in row:
            text, conf, box = word
            if conf < 65 and sum(c.isalpha() for c in text) > 2:
                same = [w for r in russian.rows for w in r if w[2][1] == box[1]
                        and min(w[2][2], box[2]) - max(w[2][0], box[0]) > (box[2] - box[0]) * 0.7
                        and w[1] > conf + 15 and re.search(r"[а-яё]{3}", w[0], re.IGNORECASE)]
                word = same[0] if same else word
            words.append(word)
        rows.append(words)
    return Reading("mix", rows)


_FULL_PRICE = re.compile(r"(?:^|[\s=])(\d{1,3}(?:[ .,]\d{3})*[.,]\d{2})\W*$")


def _slide_prices(page: Image.Image, lines: list[tuple[int, int]]) -> list[tuple[float, int]]:
    """Скользим окном в одну строку по колонке сумм: каждая сумма прочитается несколько раз."""
    heights = sorted(b - a for a, b in lines)
    pitch = heights[len(heights) // 2]
    column = page.crop((page.width * 13 // 20, 0, page.width, page.height))
    tops = list(range(0, max(1, page.height - pitch), max(3, pitch // 5)))

    def read(part: list[int]) -> list[tuple[float, int]]:
        found = []
        with tesserocr.PyTessBaseAPI(path=str(TESSDATA), lang="eng",
                                     psm=tesserocr.PSM.SINGLE_LINE) as api:
            api.SetVariable("tessedit_char_whitelist", "0123456789 .,=-")
            for top in part:
                strip = column.crop((0, top, column.width, top + pitch))
                if strip.getextrema()[0] > 120:
                    continue
                k = 40 / pitch
                strip = strip.resize((round(strip.width * k), 40), Image.LANCZOS)
                api.SetImage(ImageOps.expand(strip, 10, 255))
                m = _FULL_PRICE.search(api.GetUTF8Text().strip())
                if m and (amounts := _amounts(m[1])) and api.MeanTextConf() > 40:
                    found.append((top + pitch / 2, amounts[-1][2]))
        return found

    with ThreadPoolExecutor(2) as pool:
        return [f for part in pool.map(read, (tops[::2], tops[1::2])) for f in part]


def _with_prices(reading: Reading, prices: list[tuple[float, int]]) -> Reading:
    """Каждому товару — сумма, которую чаще всего видели между его номером и следующим."""
    photo, rows = reading.photo, reading.rows
    new = replace(photo, items=list(photo.items), options=[dict(o) for o in photo.options])
    tops = [rows[i][0][2][1] for i in photo.starts]
    end = rows[photo.end][0][2][1] if photo.end is not None else page_end(rows)
    for i, (top, bottom) in enumerate(zip(tops, [*tops[1:], end], strict=True)):
        votes = Counter(a for y, a in prices if top <= y < bottom)
        if not votes:
            continue
        amount, count = votes.most_common(1)[0]
        line = new.items[i]
        if count < 2 or amount in new.options[i]:
            continue
        if not line.total_tiyin or str(amount).endswith(str(line.total_tiyin)):
            new.items[i] = Line(line.name, amount)
        new.options[i][amount] = 1.0
    return Reading(reading.lang, rows, reading.text, new)


def page_end(rows: list[Row]) -> int:
    return rows[-1][0][2][3]


def _with_column(reading: Reading, column: Reading, left: int) -> Reading:
    """То же прочтение, но суммы справа взяты из отдельно прочитанной колонки."""
    amounts = [[(t, c, (b[0] + left, b[1], b[2] + left, b[3])) for t, c, b in row
                if any(ch.isdigit() for ch in t)] for row in column.rows]
    rows = [list(row) for row in reading.rows]
    middle = [(min(w[2][1] for w in r) + max(w[2][3] for w in r)) / 2 for r in rows]
    for part in amounts:
        if not part or not rows or not _AMOUNT.search(_join(part)):
            continue
        y = (min(w[2][1] for w in part) + max(w[2][3] for w in part)) / 2
        i = min(range(len(rows)), key=lambda k: abs(middle[k] - y))
        start = part[0][2][0]
        rows[i] = [w for w in rows[i] if (w[2][0] + w[2][2]) / 2 < start] + part
    return Reading(reading.lang, rows)


def _only_receipt(image: Image.Image) -> Image.Image:
    whole = overview(image)
    words = [w for row in _words(whole, "eng", tesserocr.PSM.SPARSE_TEXT) for w in row]
    boxes = [box for text, conf, box in words
             if conf > 60 and sum(c.isalnum() for c in text) > 2]
    if len(boxes) < 8:
        return image
    k = image.width / whole.width
    return image.crop(tuple(int(v * k) for v in text_area(boxes, whole.size)))


def _bounds(boxes: list[Box]) -> Box:
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


_WORD = re.compile(r"[а-яё].*[а-яё]|\d(?:г|л)\b", re.IGNORECASE)
_NUMERIC = re.compile(r"[\W\d_]*\d[\W\d_]*|[xX*°=]")


def _mix(russian: Reading, latin: Reading) -> Reading:
    """Слова из русского прочтения, числа из латинского, строка к строке по месту на фото."""
    rows = []
    for row in russian.rows:
        if not row:
            continue
        top, bottom = _bounds([w[2] for w in row])[1::2]
        middle = (top + bottom) / 2
        words = [w for w in row if _WORD.search(w[0])]
        numbers = [w for r in latin.rows for w in r
                   if _NUMERIC.fullmatch(w[0]) and w[2][1] < middle < w[2][3]
                   and not any(min(w[2][2], v[2][2]) - max(w[2][0], v[2][0])
                               > (w[2][2] - w[2][0]) / 2 for v in words)]
        if not any(any(c.isdigit() for c in w[0]) for w in numbers):
            numbers = [w for w in row if w not in words]
        rows.append(sorted(words + numbers, key=lambda w: w[2][0]))
    return Reading("mix", rows)


def _combine(found: list[Reading], script: str) -> Photo:
    """Собираем чек из нескольких прочтений так, чтобы товары сошлись с итогом."""
    readings = [r.photo for r in found]
    named = [r.photo for r in found if r.lang in ("mix", script)]
    votes = Counter(t for r in found if r.lang != "mix" for t in r.photo.totals)
    totals = [t for t, _ in votes.most_common()]
    shop = _best_shop([r for r in found if r.lang != "mix"])
    heights = sorted(w[0][2][3] - w[0][2][1] for r in found for w in r.rows if w)
    near = heights[len(heights) // 2] * 0.6 if heights else 0

    def build(base: Photo, amounts: list[int], total: int | None) -> Photo:
        items = []
        for i, a in enumerate(amounts):
            names = [r.items[j].name for r, j in _at(named, base.places[i], near)]
            items.append(Line(_agreed(names or [base.items[i].name]), a,
                              _quantity(a, [r.options[j] for r, j in
                                            _at(readings, base.places[i], near)])))
        return Photo(
            shop=shop, total_tiyin=total, items=items,
            happened_at=next((r.happened_at for r in readings if r.happened_at), None))

    for total in totals:
        fits = []
        for base in readings:
            rows = [_costs(_at(readings, place, near)) for place in base.places]
            if len(rows) == 1 and len(_at(readings, base.places[0], near)) < 2:
                continue  # единственный товар равен итогу: это может быть сама строка итога
            # Исправлять строки можно только под итог, который прочитан хотя бы дважды
            if fit := _fit(rows, total, 3 if votes[total] > 1 else 0):
                fits.append((fit[0], base, fit[1]))
        if fits:
            _, base, amounts = min(fits, key=lambda f: f[0])
            return build(base, amounts, total)
    for total in totals:
        if votes[total] > 1 and (found_one := _by_remainder(readings, named, total, near)):
            base, amounts, index = found_one
            photo = build(base, amounts, total)
            photo.guessed = photo.items[index].name
            return photo
    best = max(named, key=lambda r: len(r.items))
    if not best.items:
        best = max(readings, key=lambda r: len(r.items))
    photo = build(best, [i.total_tiyin for i in best.items], totals[0] if totals else None)
    photo.items = [i for i in photo.items if i.total_tiyin]
    return photo


def _costs(same: list[tuple[Photo, int]]) -> dict[int, int]:
    """Насколько сомнительна каждая сумма товара: 0 — самая подтверждённая, больше — догадка."""
    proof = Counter()
    for r, j in same:
        line = r.items[j]
        for amount, quantity in r.options[j].items():
            if amount and quantity != 1:
                proof[amount] += 2  # цена × количество = сумма
            elif amount and amount == line.total_tiyin:
                proof[amount] += 1
    best = max(proof.values(), default=0)
    guess = 4 if best > 2 else 2  # подтверждённую сумму догадкой не заменяем
    costs = {a: guess for r, j in same for a in r.options[j] if a}
    for amount, count in proof.items():
        costs[amount] = 0 if count == best else 1 if count * 2 >= best else 2
    return costs


def _at(readings: list[Photo], place: float, near: float) -> list[tuple[Photo, int]]:
    """Тот же товар в других прочтениях: по месту на чеке, а не по номеру в списке."""
    result = []
    for r in readings:
        j = min(range(len(r.places)), key=lambda k: abs(r.places[k] - place), default=None)
        if j is not None and abs(r.places[j] - place) <= near:
            result.append((r, j))
    return result


def _agreed(names: list[str]) -> str:
    """Название, на которое больше всего похожи остальные прочтения."""
    return max(names, key=lambda a: sum(SequenceMatcher(None, a, b).ratio() for b in names))


def _by_remainder(readings: list[Photo], named: list[Photo], total: int, near: float):
    """У одной цены прочитался только конец («990» вместо «27 990»): вычисляем её из итога."""
    for base in [*named, *readings]:
        best = []
        for place in base.places:
            votes = Counter()
            for r, j in _at(readings, place, near):
                for amount, quantity in r.options[j].items():
                    if amount == r.items[j].total_tiyin or quantity != 1:
                        # Цена × количество = сумма: такая строка подтверждает себя сама
                        votes[amount] += 2 if quantity != 1 else 1
            votes.pop(0, None)
            amount, count = votes.most_common(1)[0] if votes else (0, 0)
            # Начало числа теряется часто, а лишнее не появляется: «490» и «31 490» — это 31 490
            longer = [a for a in votes if a > amount > 0 and str(a).endswith(str(amount))]
            if longer:
                amount = max(longer, key=votes.__getitem__)
                count += votes[amount]
            best.append((amount, count))
        for i, (amount, _) in enumerate(best):
            others = [b for j, b in enumerate(best) if j != i]
            rest = total - sum(a for a, _ in others)
            # Все остальные цены прочитаны дважды, а конец этой совпал с остатком
            if (others and rest > 0 and amount >= 10000 and str(rest).endswith(str(amount))
                    and all(n > 1 and a for a, n in others)):
                return base, [rest if j == i else a for j, (a, _) in enumerate(best)], i
    return None


_BRANDS = ("Korzinka", "Makro", "Havas", "Baraka Market", "Carrefour", "Magnum", "Galmart", "Olma")


def _brand(found: list[Reading]) -> str:
    """Известную сеть узнаём и с ошибкой в букве, но только в шапке чека."""
    for reading in found:
        head = " ".join(reading.text.splitlines()[:14])
        head = re.split(r"\s1\s?[.,]\s?[^\W\d]", head)[0].lower()
        words = re.findall(r"[^\W\d_]+", head)
        for brand in _BRANDS:
            size = len(brand.split())
            for i in range(len(words) - size + 1):
                if SequenceMatcher(None, " ".join(words[i:i + size]), brand.lower()).ratio() > 0.85:
                    return brand
    return ""


def _best_shop(found: list[Reading]) -> str:
    """Название магазина бывает латиницей и в русском чеке: верим более уверенному прочтению."""
    if brand := _brand(found):
        return brand

    def sure(reading: Reading) -> float:
        parts = reading.photo.shop.split()
        conf = [c for word, c, _ in reading.words if any(p in word for p in parts)]
        return sum(conf) / len(conf) if conf else 0
    return max(found, key=lambda r: (bool(r.photo.shop), sure(r))).photo.shop


def _quantity(amount: int, options: list[dict[int, float]]) -> float:
    good = Counter(row[amount] for row in options if amount in row)
    return max(good, key=lambda q: (q != 1, good[q]), default=1)


def _fit(rows: list[dict[int, int]], total: int, budget: int) -> tuple[int, list[int]] | None:
    """Одна сумма из каждой строки, вместе ровно total. В rows — цена замены каждой суммы.
    Чем меньше замен, тем меньше риск случайного совпадения."""
    if not rows:
        return None
    paths = {0: (0, ())}  # набранная сумма: (цена замен, выбранные суммы)
    for row in rows:
        step = {}
        for done, (spent, chosen) in paths.items():
            for amount, cost in row.items():
                new, price = done + amount, spent + cost
                if new <= total and price <= budget and (new not in step or price < step[new][0]):
                    step[new] = (price, (*chosen, amount))
        paths = dict(sorted(step.items(), key=lambda p: p[1][0])[:3000])
    return (paths[total][0], list(paths[total][1])) if total in paths else None


def _inside(rows: list[Row]) -> list[Row]:
    """За пределами уверенно прочитанного текста только фон и края бумаги."""
    sure = [box for row in rows for text, conf, box in row if conf > 75 and len(text) > 2]
    if len(sure) > 5:
        left, top, right, bottom = _bounds(sure)
        rows = [[w for w in row if w[1] > 5 and w[2][0] > left - 25 and w[2][2] < right + 25
                 and w[2][1] > top - 60 and w[2][3] < bottom + 60] for row in rows]
    return [row for row in rows if row]


_LINE = 44  # высота строки, при которой Tesseract точнее всего


def _read(page: Image.Image, lang: str, lines: list[tuple[int, int]] | None,
          size: int = _LINE, pad: int = 2) -> Reading:
    """Читаем строку за строкой: на чеке они стоят слишком тесно для чтения целиком."""
    level = tesserocr.RIL.WORD
    rows: list[Row] = []
    with tesserocr.PyTessBaseAPI(path=str(TESSDATA), lang=lang,
                                 psm=tesserocr.PSM.SINGLE_LINE) as api:
        for top, bottom in lines or text_lines(page, 0, 1):
            top, bottom = max(0, top - pad), min(page.height, bottom + pad + 1)
            k = size / (bottom - top)
            strip = page.crop((0, top, page.width, bottom)).resize(
                (max(1, round(page.width * k)), size), Image.LANCZOS)
            api.SetImage(ImageOps.expand(strip, 10, 255))
            api.Recognize(timeout=2_000)
            found, row = api.GetIterator(), []
            for word in tesserocr.iterate_level(found, level) if found else ():
                if (box := word.BoundingBox(level)) and (text := word.GetUTF8Text(level).strip()):
                    x0, x1 = (box[0] - 10) / k, (box[2] - 10) / k
                    row.append((text, word.Confidence(level), (int(x0), top, int(x1), bottom)))
            # Мусор с края бумаги: неуверенные обрывки без цифр в конце строки
            while row and row[-1][1] < 50 and not any(c.isdigit() for c in row[-1][0]):
                row.pop()
            if row:
                rows.append(row)
    return Reading(lang, _inside(rows))


def _words(image: Image.Image, lang: str, mode: int) -> list[Row]:
    level = tesserocr.RIL
    rows: list[Row] = []
    with tesserocr.PyTessBaseAPI(path=str(TESSDATA), lang=lang, psm=mode) as api:
        api.SetImage(image)
        api.Recognize(timeout=15_000)
        found = api.GetIterator()
        for word in tesserocr.iterate_level(found, level.WORD) if found else ():
            if word.IsAtBeginningOf(level.TEXTLINE) or not rows:
                rows.append([])
            if box := word.BoundingBox(level.WORD):
                rows[-1].append((word.GetUTF8Text(level.WORD), word.Confidence(level.WORD), box))
    return rows


def _join(row: Row) -> str:
    line, end = "", None
    for text, _, box in row:
        gap = "" if end is None else "\t" if box[0] - end > 1.3 * (box[3] - box[1]) else " "
        line, end = line + gap + text, box[2]
    return line


_AMOUNT = re.compile(r"(?<![\d.,])(\d{1,3}(?:[ .,'’]\d{3})+|\d+)(?:[.,](\d{2}))?(?![\d.,]*\d)"
                     r"(?![^\W\d_])(?!\s?(?:г|гр|кг|л|мл|шт|g|gr|kg|l|ml|dona|sht)\b)", re.IGNORECASE)
_TOTAL = re.compile(r"итог|\b[uv]+t+[o0]r[o0]\b|\b[tт][oо][rгr][oо]\b|\b\w?ami\b|к оплате|всего|\bжами|\bjami|to['’‘`]?lov"
                    r"|\btotal", re.IGNORECASE)
_PAID = re.compile(r"\b(?:карта|karta|uzcard|humo)\b", re.IGNORECASE)
_NOT_TOTAL = re.compile(r"ндс|\b[hн][дdaа][cс]\b|qqs|ққс|скидк|chegirma|сдач|qaytim|бонус", re.IGNORECASE)
_NOISE = re.compile(
    r"\bндс|\b[hн][дdaа][cс]\b|[qo0][qo0][s5]\s*12|qqs|ққс|скидк|chegirma|сдач|qaytim"
    r"|\bинн\b|\bstir\b|\bстир\b|\bкасс|\bkassa|\bчек\b|\bchek\b|мхик|m[xh]i[kc]|ikpu|икпу"
    r"|штрих|shtrix|\bтел[.:]|\btel[.:]|\bадрес|manzil|\bналич|naqd|\bкарт[аы]?\b|\bkarta\b"
    r"|uzcard|humo|терминал|\bдата\b|\bsana\b|\bвремя|\bvaqt|\bфм\b|\bфиск|fiskal|\bсмена"
    r"|\bsmena|www|http|спасибо|rahmat|№\s*\d|\bг\.\s|\bул\.|ko['’‘]cha",
    re.IGNORECASE)
_LONG_CODE = re.compile(r"\d{12,}")  # МХИК или штрихкод
_DATE = re.compile(r"(\d{2})[./-](\d{2})[./-](20\d{2})(?:\D{1,4}(\d{2}):(\d{2}))?")
_ISO_DATE = re.compile(r"(20\d{2})[./-](\d{2})[./-](\d{2})(?:\D{1,4}(\d{2}):(\d{2}))?")
_COMPANY = re.compile(r"\b[oо0]{3}\b|\bип\b|\bчп\b|мчж|mchj|\bxk\b|\bок\b|\bao\b|\bук\b|магазин|market"
                      r"|маркет", re.IGNORECASE)
_QUOTED = re.compile(r"[\"“”„«'‘’*]{1,2}([^\W\d][^\"“”„«»]{2,40}?)[\"“”»'‘’*]{1,2}")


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
    name = re.sub(r"^\W*(?:\w{1,3}\s+){0,2}\d{1,2}\s*(?:[.)]\s*|,\s+)(?=[^\W\d]|[*\"«“„])", "", name)  # номер строки
    name = re.sub(r"^\W*(?:\w\s+)?(?:[0OОoо]{3}|MCHJ|МЧЖ|ИП|ЧП)\s+", "", name)  # ООО
    name = re.sub(r"(?:\s+[^\W\d]{1,2})?\W*$", "", name) if re.search(
        r"\s(?:[^\W\d]|ee|ее)\W*$", name) else name  # мусор с края бумаги
    # «2 x 5 000 =» в конце названия
    name = re.sub(r"\s+\d+(?:[.,]\d+)?\s*(?:шт|dona|кг|kg)?\.?\s*[xх×*]\s*[\d .,]*=?\s*$", "", name,
                  flags=re.IGNORECASE)
    return " ".join(name.split()).strip(" .,:;=-—_|*\"'«»")[:200]


_SIGN = r"[xх×*%°\"“”'’‘^]"
_UNIT = r"(?:шт|dona|d[o0]na|sht|кг|kg|[gг9])?\.?"
_TIMES = re.compile(r"(\d+(?:[.,]\d{1,3})?)\s*" + _UNIT + r"\s*" + _SIGN + r"+\s*$", re.IGNORECASE)
_GRAMS = re.compile(r"(?:^|\s)(\d{2,5}?)\s*[gгдq9]?\s*" + _SIGN + r"*\s*$", re.IGNORECASE)
_DISCOUNT = re.compile(r"\s*[-–—«~]+\s*(\d{1,3}(?:[ .,'’]\d{3})*(?:[.,]\d{2})?)$")
_PRICE_END = re.compile(r"\d{1,3}(?:[ .,'’]\d{3})+(?:[.,]\d{2})?$|\d+(?:[.,]\d{2})?$")


def _number(text: str) -> float:
    return float(text.replace(",", "."))


def _price_and_quantity(text: str, total: int | None) -> tuple[int, float, int] | None:
    """«2 x 5 000,00» или «684g*19,890 - 616,00»: цена, количество и скидка.

    Знак умножения часто читается как цифра, поэтому, если сумма известна,
    ищем разбиение, которое её даёт."""
    text = text.rstrip(" \t=-—:|")
    if total is not None and (cut := _DISCOUNT.search(text)):
        off = _amounts(cut[1])
        if off and (deal := _price_and_quantity(text[:cut.start()], total + off[0][2])):
            price, quantity, _ = deal
            if abs(price * quantity - total - off[0][2]) <= 100:
                return price, quantity, off[0][2]
    strict = None
    for start in range(max(0, len(text) - 14), len(text)):
        if not text[start].isdigit() or not _PRICE_END.fullmatch(text, start):
            continue
        found = _amounts(text[start:])
        if len(found) != 1:
            continue
        price, before = found[0][2], text[:start]
        times = _TIMES.search(before)
        if times and (quantity := _number(times[1])):
            strict = strict or (price, quantity, 0)
        if total is None:
            continue
        # Последний знак перед ценой — умножение, как бы он ни прочитался
        for head in (before.rstrip(), before.rstrip()[:-1].rstrip()):
            m = re.search(r"(?:^|\s)(\d{1,3}(?:[.,]\d{1,3})?)\s*" + _UNIT + "$", head, re.IGNORECASE)
            if m and (quantity := _number(m[1])) and abs(price * quantity - total) <= 100:
                return price, quantity, 0
            grams = _GRAMS.search(head)
            if grams and abs(price * int(grams[1]) / 1000 - total) <= 100:
                return price, int(grams[1]) / 1000, 0
    # «1200» граммов дают цену за килограмм, а не за штуку
    return strict if strict and (strict[1] < 100 or strict[1] % 1) else None


def _round_zeros(value: int, count: int) -> int:
    text = str(value)
    tail = text[max(1, len(text) - count):]
    return int(text[:len(text) - len(tail)] + re.sub(r"[689]", "0", tail))


_NUMBERED = re.compile(r"^\W*(?:[^\W\d]{1,2}\s+)?\d{1,2}\s?[.,]\s?(?=\W{0,3}[^\W\d_]{2})")


def parse_text(text: str) -> Photo:
    text = re.sub(r"(?<=\d)([.,]) (?=\d{2,3}(?!\d))", r"\1", text)  # «6, 500, 00»
    text = re.sub(r"(\d,\d{3}\.\d\d)\d(?!\d)", r"\1", text)  # лишняя цифра на краю
    text = re.sub(r"(?<=[\d., ])[OОoо](?=[\d., OОoо]*(?:\s|$))(?<=[\d.,][OОoо])", "0", text)
    # Большой пробел отделяет колонку сумм
    lines = [re.sub(r"[ \t]{2,}", "\t", line.strip()) for line in text.splitlines() if line.strip()]
    photo = Photo(happened_at=_find_date(text))

    first_total = len(lines)
    totals, paid = [], []
    for i, line in enumerate(lines):
        is_total = _TOTAL.search(line) and not _NOT_TOTAL.search(line)
        if is_total or _PAID.search(line):
            found = _amounts(line) or (_amounts(lines[i + 1]) if i + 1 < len(lines)
                                       and _letters(lines[i + 1]) < 3 else [])
            if found:
                (totals if is_total else paid).append(found[-1][2])
            if is_total:
                first_total = min(first_total, i)
        if first_total < i and re.search(r"bonus|бонус", line, re.IGNORECASE):
            break  # дальше накопленные бонусы, а не этот чек
    photo.total_tiyin = max(totals, default=None)
    photo.totals = [t for v in [*totals, *paid] for t in dict.fromkeys((v, v // 100 * 100))]

    header = [line for line in lines[:6] if _letters(line) >= 4 and not _amounts(line)
              and not _NOISE.search(line)]
    quoted = [m[1] for line in lines[:6] if (m := _QUOTED.search(line))]
    company = [line for line in header if _COMPANY.search(line)]
    photo.shop = _clean((quoted or company or header or [""])[0])

    placed = []
    photo.end = first_total if first_total < len(lines) else None
    numbered = sum(bool(_NUMBERED.search(line)) for line in lines[:first_total]) > 1
    name, waiting, opened = "", False, 0
    for number, line in enumerate(lines[:first_total]):
        if numbered and (m := _NUMBERED.search(line)):
            if name:  # у прошлого товара цена не прочиталась
                photo.items.append(Line(name, 0))
                photo.options.append({0: 1.0})
                placed.append(opened)
            line, name = line[m.end():], ""
            photo.starts.append(number)
            opened = number
            waiting = True
        elif numbered and not waiting:
            continue  # второе название, налог и коды уже записанного товара
        if (_NOISE.search(line) or _LONG_CODE.search(line) or _DATE.search(line)
                or _ISO_DATE.search(line)):
            continue
        amounts = _amounts(line)
        if not amounts or amounts[-1][2] < 100 * 100 or len(line) - amounts[-1][1] > 6:
            if _letters(line) >= 3 and not (numbered and name):
                name = _clean(line)
            continue
        start, end, amount = amounts[-1]
        quantity = 1.0
        if deal := _price_and_quantity(line[:start], amount):
            price, quantity, off = deal
            product = round(price * quantity / 100) * 100 - off
            close = abs(product - amount) <= 100
            options = {amount: quantity if close else 1.0}
            if not close:
                options[product] = quantity
        elif (deal := _price_and_quantity(line[:end], None)) and deal[1]:
            # Сумма справа не прочиталась, есть только «2 x 5 000»
            price, quantity, _ = deal
            amount = round(price * quantity / 100) * 100
            options = {amount: quantity, price: 1.0}
        else:
            options = {amount: 1.0}
        options.setdefault(amount // 100 * 100, options[amount])
        for zeros in (1, 2, 3):  # ноль часто читается как 6, 8 или 9
            options.setdefault(_round_zeros(amount // 100, zeros) * 100, options[amount])
        own = _clean(line[:start])
        title = own if _letters(own) >= 3 and not (numbered and name) else name
        if title and amount <= (photo.total_tiyin or MAX_TIYIN):
            photo.items.append(Line(title, amount, options[amount]))
            photo.options.append(options)
            placed.append(opened if numbered else number)
            name, waiting = "", False
    if numbered and name:
        photo.items.append(Line(name, 0))
        photo.options.append({0: 1.0})
        placed.append(opened)
    photo.places = placed[:100]
    if len(photo.starts) != len(photo.items) or len(photo.items) > 100:
        photo.starts = []  # номера и товары не совпали один к одному
    photo.items, photo.options = photo.items[:100], photo.options[:100]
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
