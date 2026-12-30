"""Чек целиком: карточка до записи, вопросы к человеку, сохранение, поиск.

Ничего не придумываем: чего не видно, о том спрашиваем, а сомнительное показываем.
"""

import re
import zlib
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Self
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError

from app.core import photos, service
from app.core.categories import category_title
from app.core.entry import BadDate, at_noon, parse_day
from app.core.money import fmt
from app.core.purchases import in_uzum
from app.core.receipt import ReceiptQr, parse_qr
from app.db.models import Receipt, ReceiptDraft, ReceiptItem, Transaction, utcnow

PAYMENTS = {"card": "Карта", "cash": "Наличные", "mixed": "Карта и наличные"}
NO_SHOP = "Магазин не указан"
MONTHS = ("январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь",
          "октябрь", "ноябрь", "декабрь")
SOURCES = ("receipt_photo", "receipt_qr")


class SameReceipt(ValueError):
    """Этот чек уже сохранён. Второй раз не записываем."""

    def __init__(self, tx: Transaction | None = None):
        super().__init__("Этот чек уже сохранён")
        self.tx = tx


class Gone(ValueError):
    """Черновика уже нет: чек сохранили или отменили."""


@dataclass
class Item:
    name: str
    total_tiyin: int = 0  # за всё количество, скидка уже вычтена; 0 — цена не видна
    quantity: float = 1
    discount_tiyin: int = 0
    doubt: str = ""  # price, quantity, computed

    @property
    def unit_tiyin(self) -> int:
        """Цена за штуку или килограмм до скидки, как её печатают на чеке."""
        return round((self.total_tiyin + self.discount_tiyin) / (self.quantity or 1))


@dataclass
class Card:
    shop: str = ""
    total_tiyin: int = 0
    discount_tiyin: int = 0
    payment: str = ""
    happened_at: str = ""  # UTC; пусто — даты не видно
    timed: bool = True  # False: виден только день
    category: str = ""  # пусто — подберём по названию
    qr: str = ""
    items: list[Item] = field(default_factory=list)
    doubts: list[str] = field(default_factory=list)  # shop, day, total, discount
    unknown: list[str] = field(default_factory=list)  # человек ответил «не видно»
    waiting: str = ""  # какое поле человек сейчас пишет в чате
    asked_at: float = 0

    @classmethod
    def load(cls, data: dict) -> Self:
        data = deepcopy(data)  # иначе правка попадёт и в старое значение, и база не заметит перемены
        return cls(**data | {"items": [Item(**i) for i in data.get("items", [])]})

    def dump(self) -> dict:
        return asdict(self)

    @property
    def at(self) -> datetime | None:
        return datetime.fromisoformat(self.happened_at) if self.happened_at else None

    @property
    def link(self) -> ReceiptQr | None:
        return parse_qr(self.qr) if self.qr else None

    @property
    def stamp(self) -> str:
        """Меняется вместе с чеком: старая кнопка «Всё верно» не подтвердит новые данные."""
        body = repr((self.shop, self.total_tiyin, self.discount_tiyin, self.payment, self.happened_at,
                     self.category, self.items))
        return f"{zlib.crc32(body.encode()):08x}"

    def settle(self, name: str) -> None:
        """Человек сам указал это поле: сомнений больше нет."""
        self.doubts = [d for d in self.doubts if d != name]
        self.unknown = [u for u in self.unknown if u != name]


def from_photo(photo) -> Card:
    shop = "" if photo.shop == "Чек" else photo.shop
    inside = sum(i.discount_tiyin for i in photo.items)
    card = Card(
        shop=shop, total_tiyin=photo.total_tiyin or 0, discount_tiyin=photo.discount_tiyin or inside,
        payment=photo.payment, happened_at=photo.happened_at.isoformat() if photo.happened_at else "",
        timed=photo.timed, qr=photo.qr.url if photo.qr else "",
        items=[Item(i.name, i.total_tiyin, i.quantity, i.discount_tiyin, i.doubt) for i in photo.items],
        doubts=list(photo.doubts))
    # Скидку внизу чека проверяем суммой. Если её ничто не подтверждает, пусть посмотрит человек
    goods = sum(i.total_tiyin for i in photo.items)
    card.settle("discount")
    if card.discount_tiyin not in (0, inside, goods - card.total_tiyin):
        card.doubts.append("discount")
    return card


def difference(card: Card) -> int:
    """Товары с учётом скидки минус итог. Скидка бывает уже вычтена из цен, а бывает и нет."""
    if not card.items or not card.total_tiyin:
        return 0
    goods = sum(i.total_tiyin for i in card.items)
    outside = max(0, card.discount_tiyin - sum(i.discount_tiyin for i in card.items))
    return 0 if goods == card.total_tiyin else goods - outside - card.total_tiyin


def missing(card: Card) -> list[str]:
    """Чего не видно на чеке. Об этом спрашиваем до записи."""
    lost = [name for name, value in (("total", card.total_tiyin), ("shop", card.shop),
                                     ("day", card.happened_at)) if not value]
    lost += [f"price:{n}" for n, i in enumerate(card.items) if not i.total_tiyin]
    lost += [] if card.payment else ["payment"]
    return [name for name in lost if name not in card.unknown]


def rest_price(card: Card, index: int) -> int:
    """Подсказка для вопроса: сколько остаётся на единственный товар без цены."""
    if any(not i.total_tiyin for n, i in enumerate(card.items) if n != index):
        return 0
    return max(0, -difference(card))


def quantity_text(quantity: float) -> str:
    return f"{quantity:.10g}".replace(".", ",")


def concerns(s, user, card: Card, tx: Transaction | None = None) -> list[str]:
    """Что человек должен подтвердить перед записью. Пусто — всё прочитано уверенно и сошлось."""
    found = []
    if gap := difference(card):
        goods = sum(i.total_tiyin for i in card.items)
        found.append(f"Товаров на {fmt(goods)}"
                     + (f", скидка {fmt(card.discount_tiyin)}" if card.discount_tiyin else "")
                     + f", а итог {fmt(card.total_tiyin)}. Разница {fmt(abs(gap))}.")
    if tx:
        return found
    if not card.items:
        found.append("Товаров не видно, сохранится только сумма.")
    known = {"shop": f"магазин: {card.shop}", "day": f"дата: {when_text(user, card)}",
             "total": f"итог: {fmt(card.total_tiyin)}", "discount": f"скидка: {fmt(card.discount_tiyin)}"}
    found += [f"Прочитал неуверенно {known[d]}." for d in card.doubts if d in known]
    for n, i in enumerate(card.items, 1):
        name = f"{n}. «{i.name[:40]}»"
        if not i.total_tiyin:
            found.append(f"{name}: цена не указана.")
        elif i.doubt == "computed":
            found.append(f"{name}: цена на чеке не видна, по итогу выходит {fmt(i.total_tiyin)}.")
        elif i.doubt == "price":
            found.append(f"{name}: проверьте цену, прочитал {fmt(i.total_tiyin)}.")
        elif i.doubt == "quantity":
            found.append(f"{name}: не разобрал количество или вес, поставил {quantity_text(i.quantity)}.")
    if card.happened_at and not card.timed:
        found.append("Время покупки не видно, сохранится только день.")
    if "payment" in card.unknown and not card.payment:
        found.append("Способ оплаты не указан.")
    if card.at and (known := in_uzum(s, user, [i.total_tiyin for i in card.items if i.total_tiyin],
                                     service.local_time(user, card.at).date())):
        found.append("Из Uzum уже записано: " + ", ".join(f"«{t.merchant[:40]}»" for t in known[:5])
                     + ". Если это тот же заказ, не сохраняйте чек.")
    if old := service.find_repeat(s, user, card.shop or NO_SHOP, card.total_tiyin, card.at,
                                  source="receipt_photo"):
        found.append(service.repeat_text(user, old) + " Сохраняйте, только если это другая покупка.")
    return found


def when_text(user, card: Card) -> str:
    if not card.at:
        return "не видно"
    return f"{service.local_time(user, card.at):{'%d.%m.%Y %H:%M' if card.timed else '%d.%m.%Y'}}"


def parse_when(text: str, user) -> tuple[datetime, bool] | None:
    """«30.12.2026 12:48» или только день. None, если это не дата. BadDate — она не наступила."""
    m = re.fullmatch(r"(\S+)(?:[ ,]+(\d{1,2})[:.](\d{2}))?", text.strip())
    zone = ZoneInfo(user.timezone)
    day = parse_day(m[1], service.today(user)) if m else None
    if not day:
        return None
    if day.year < 2000:
        raise BadDate
    if not m[2]:
        return at_noon(day, zone), False
    try:
        clock = time(int(m[2]), int(m[3]))
    except ValueError:
        raise BadDate from None
    moment = datetime.combine(day, clock, zone).astimezone(UTC).replace(tzinfo=None)
    if moment > utcnow() + timedelta(minutes=10):
        raise BadDate
    return moment, True


# --- черновики ---

def find_same(s, user, card: Card, photo_hash: str = "", skip: int | None = None) -> Transaction | None:
    """Точно тот же чек: номер, файл фото или сумма вместе с минутой покупки."""
    if (link := card.link) and (tx := service.find_receipt(s, user, link)) and tx.id != skip:
        return tx
    for tx, receipt in s.execute(select(Transaction, Receipt).join(Receipt).where(
            Transaction.user_id == user.id, Transaction.id != (skip or 0)).order_by(Transaction.id.desc())):
        if photo_hash and receipt.photo_hash == photo_hash:
            return tx
        # Номера у обоих есть и разные: это два чека, даже если сумма и минута совпали
        numbers = receipt.fiscal_key and link
        if (not numbers and card.at and card.timed and receipt.timed and card.total_tiyin == tx.amount_tiyin
                and card.at.replace(second=0) == tx.happened_at.replace(second=0, microsecond=0)):
            return tx
    return None


def new_draft(s, user, card: Card, data: bytes = b"", tx: Transaction | None = None) -> ReceiptDraft:
    """Фото сначала на диск, потом запись в базу: ссылки на несуществующий файл не будет."""
    sha = photos.digest(data) if data else ""
    old = list(s.scalars(select(ReceiptDraft).where(
        ReceiptDraft.user_id == user.id,
        ReceiptDraft.transaction_id == tx.id if tx else
        (ReceiptDraft.photo_hash == sha) & ReceiptDraft.transaction_id.is_(None) & (ReceiptDraft.photo_hash != ""))))
    draft = ReceiptDraft(user_id=user.id, transaction_id=tx and tx.id, data=card.dump(),
                         photo=photos.put(user.id, data) if data else "", photo_hash=sha)
    s.add(draft)
    for d in old:  # то же фото прислали ещё раз: оставляем один черновик
        s.delete(d)
    s.commit()
    for d in old:
        photos.remove(d.photo)
    return draft


def get_draft(s, user, draft_id: int) -> ReceiptDraft | None:
    return s.scalar(select(ReceiptDraft).where(ReceiptDraft.id == draft_id, ReceiptDraft.user_id == user.id))


def drafts(s, user) -> list[ReceiptDraft]:
    """Прочитанные, но не сохранённые чеки. Правки сохранённых сюда не входят."""
    return list(s.scalars(select(ReceiptDraft).where(
        ReceiptDraft.user_id == user.id, ReceiptDraft.transaction_id.is_(None))
        .order_by(ReceiptDraft.id.desc())))


def store(s, draft: ReceiptDraft, card: Card) -> None:
    draft.data = card.dump()
    s.commit()


def drop_draft(s, draft: ReceiptDraft) -> None:
    name = draft.photo
    s.delete(draft)
    s.commit()
    photos.remove(name)


# --- сохранение ---

def save(s, user, card: Card, draft: ReceiptDraft | None = None) -> Transaction:
    """Новый чек. Всё или ничего; черновик исчезает в той же записи, поэтому дубля не будет."""
    if same := find_same(s, user, card, draft.photo_hash if draft else ""):
        raise SameReceipt(same)
    photo, sha = (draft.photo, draft.photo_hash) if draft else ("", "")
    if draft and s.execute(delete(ReceiptDraft).where(ReceiptDraft.id == draft.id)).rowcount != 1:
        s.rollback()
        raise Gone
    try:
        return service.add_expense(
            s, user, card.shop or NO_SHOP, card.total_tiyin, card.category or None, card.link,
            [(i.name, i.total_tiyin, i.quantity, i.discount_tiyin) for i in card.items], card.at,
            receipt={"discount_tiyin": card.discount_tiyin, "payment": card.payment,
                     "timed": bool(card.at and card.timed),
                     "photo": photo, "photo_hash": sha})
    except (service.DuplicateReceipt, IntegrityError):
        s.rollback()
        raise SameReceipt from None


def get_receipt(s, user, tx: Transaction) -> Receipt | None:
    return s.scalar(select(Receipt).where(Receipt.transaction_id == tx.id, Receipt.user_id == user.id))


def from_tx(s, user, tx: Transaction) -> Card:
    """Сохранённый чек обратно в карточку, чтобы показать или исправить."""
    receipt = get_receipt(s, user, tx)
    rows = s.scalars(select(ReceiptItem).where(ReceiptItem.transaction_id == tx.id).order_by(ReceiptItem.id))
    card = Card(
        shop="" if tx.merchant == NO_SHOP else tx.merchant, total_tiyin=tx.amount_tiyin,
        happened_at=tx.happened_at.isoformat(), category=tx.category, timed=bool(receipt and receipt.timed),
        items=[Item(i.name, i.total_tiyin, i.quantity, i.discount_tiyin) for i in rows])
    if receipt:
        card.discount_tiyin, card.payment, card.qr = receipt.discount_tiyin, receipt.payment, receipt.url or ""
    # Эти поля человек уже видел пустыми и сохранил так: второй раз не спрашиваем
    card.unknown = missing(card)
    return card


def item_text(i: Item) -> str:
    text = fmt(i.total_tiyin) if i.total_tiyin else "цена не указана"
    if i.quantity != 1:
        text = quantity_text(i.quantity) + (f" × {fmt(i.unit_tiyin)} = {text}" if i.total_tiyin else f", {text}")
    return text + (f", скидка {fmt(i.discount_tiyin)}" if i.discount_tiyin else "")


def changes(user, old: Card, new: Card) -> list[str]:
    """Что изменится в сохранённом чеке: было → станет."""
    def view(card: Card) -> dict[str, str]:
        return {"Магазин": card.shop or NO_SHOP, "Дата": when_text(user, card), "Итог": fmt(card.total_tiyin),
                "Скидка": fmt(card.discount_tiyin), "Оплата": PAYMENTS.get(card.payment, "не указана"),
                "Категория": category_title(card.category) if card.category else "подобрать автоматически"}
    before, after = view(old), view(new)
    lines = [f"{k}: {before[k]} → {after[k]}" for k in before if before[k] != after[k]]
    a = [(i.name, item_text(i)) for i in old.items]
    b = [(i.name, item_text(i)) for i in new.items]
    if len(a) == len(b):
        lines += [f"{n}. {x[0]}, {x[1]} → {y[0]}, {y[1]}" for n, (x, y) in enumerate(zip(a, b, strict=True), 1)
                  if x != y]
    else:
        lines += [f"Убрать: {n}, {t}" for n, t in _minus(a, b)] + [f"Добавить: {n}, {t}" for n, t in _minus(b, a)]
    return lines


def _minus(a: list, b: list) -> list:
    left = list(b)
    result = []
    for x in a:
        if x in left:
            left.remove(x)
        else:
            result.append(x)
    return result


def change(s, user, tx: Transaction, card: Card, draft: ReceiptDraft | None = None) -> Transaction:
    """Исправить сохранённый чек. Вызываем только после подтверждения человека."""
    if same := find_same(s, user, card, skip=tx.id):
        raise SameReceipt(same)
    if draft and s.execute(delete(ReceiptDraft).where(ReceiptDraft.id == draft.id)).rowcount != 1:
        s.rollback()
        raise Gone
    receipt = get_receipt(s, user, tx)
    if not receipt:
        receipt = Receipt(user_id=user.id, transaction_id=tx.id)
        s.add(receipt)
    tx.merchant, tx.amount_tiyin = card.shop or NO_SHOP, card.total_tiyin
    tx.happened_at = card.at or tx.happened_at
    tx.category = card.category or service.pick_category(s, user, tx.merchant, [i.name for i in card.items])
    receipt.discount_tiyin, receipt.payment, receipt.timed = card.discount_tiyin, card.payment, card.timed
    s.execute(delete(ReceiptItem).where(ReceiptItem.transaction_id == tx.id))
    service.add_items(s, tx, [(i.name, i.total_tiyin, i.quantity, i.discount_tiyin) for i in card.items])
    if card.items and tx.source == "receipt_qr":
        tx.source = "receipt_photo"
    s.commit()
    return tx


def can_attach(s, user, tx: Transaction) -> bool:
    receipt = get_receipt(s, user, tx)
    return bool(receipt and not receipt.photo and tx.source in SOURCES)


def attach(s, user, tx: Transaction, draft: ReceiptDraft) -> None:
    """К сохранённому чеку без фото добавить фото и то, чего в нём не было. Готовое не трогаем."""
    receipt, card = get_receipt(s, user, tx), Card.load(draft.data)
    # Условие в самой записи: второе нажатие ничего не перезапишет
    if s.execute(update(Receipt).where(Receipt.id == receipt.id, Receipt.photo == "").values(
            photo=draft.photo, photo_hash=draft.photo_hash, payment=receipt.payment or card.payment,
            discount_tiyin=receipt.discount_tiyin or ("discount" not in card.doubts and card.discount_tiyin) or 0,
            **({"fiscal_key": card.link.fiscal_key, "url": card.link.url}
               if card.link and not receipt.fiscal_key else {}))).rowcount != 1:
        s.rollback()
        raise Gone
    s.delete(draft)
    s.commit()


def saved_text(s, user, tx: Transaction, title: str = "Сохранено") -> str:
    """Сколько потрачено, считаем за месяц самого чека."""
    local = service.local_time(user, tx.happened_at)
    total = sum(t.amount_tiyin for t in service.month_expenses(s, user, local.year, local.month))
    return (f"{title}\nСумма чека: {fmt(tx.amount_tiyin)}\n"
            f"Потрачено за {MONTHS[local.month - 1]} {local.year}: {fmt(total)}")


# --- история ---

def _period(text: str, today: date) -> tuple[date, date] | None:
    """«30.12», «30.12.2026», «вчера», «12.2026», «декабрь», «декабрь 2026»."""
    text = text.strip().lower()
    try:
        if day := parse_day(text, today):
            return day, day
    except BadDate:
        return None
    if m := re.fullmatch(r"(\d{1,2})\.(\d{4})", text):
        month, year = int(m[1]), int(m[2])
    elif (m := re.fullmatch(r"([а-яё]{3,8})(?:\s+(\d{4}))?", text)) and (
            hits := [n for n, name in enumerate(MONTHS, 1) if m[1] in (name, name[:-1] + "я", name + "а")]):
        month = hits[0]
        year = int(m[2]) if m[2] else today.year - (month > today.month)
    else:
        return None
    if not 1 <= month <= 12 or not 2000 <= year <= 9000:
        return None
    following = service.shift_month(year, month, 1)
    return date(year, month, 1), date(*following, 1) - timedelta(days=1)


def _has(query: str, text: str) -> bool:
    """Все слова запроса есть в тексте. Одна-две ошибки чтения в длинном слове не мешают."""
    words = re.findall(r"\w+", text.casefold())
    return all(any(q in w or (len(q) >= 4 and service.similar(q, w[:len(q) + 1]) >= 0.75) for w in words)
               for q in re.findall(r"\w+", query.casefold()))


def history(s, user, query: str = "", day: date | None = None) -> list[tuple[Transaction, list[ReceiptItem]]]:
    """Все чеки, новые сверху. query — магазин, товар или дата. С товаром вернутся совпавшие строки."""
    period = (day, day) if day else _period(query, service.today(user)) if query.strip() else None
    text = "" if period and not day else query.strip()
    txs = list(s.scalars(select(Transaction).where(
        Transaction.user_id == user.id, Transaction.source.in_(SOURCES))
        .order_by(Transaction.happened_at.desc(), Transaction.id.desc())))
    if period:
        txs = [t for t in txs if period[0] <= service.local_time(user, t.happened_at).date() <= period[1]]
    if not text or not re.search(r"\w", text):
        return [(t, []) for t in txs]
    items: dict[int, list[ReceiptItem]] = {}
    for item in s.scalars(select(ReceiptItem).join(Transaction).where(
            Transaction.user_id == user.id).order_by(ReceiptItem.id)):
        items.setdefault(item.transaction_id, []).append(item)
    result = []
    for t in txs:
        hits = [i for i in items.get(t.id, []) if _has(text, i.name)]
        if hits or _has(text, t.merchant):
            result.append((t, hits))
    return result
