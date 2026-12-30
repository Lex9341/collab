"""Черновик покупок Uzum: что записать, о чём спросить и что уже записано."""

import itertools
from dataclasses import dataclass, field
from datetime import date, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core import service
from app.core.entry import at_noon
from app.core.money import fmt
from app.core.orders import Item, Screen
from app.db.models import Receipt, ReceiptItem, Transaction

SOURCE = "uzum_market"


def find_saved(s, user, name: str, total_tiyin: int, quantity: float, day: date | None) -> Transaction | None:
    """Такая же покупка уже есть: из скриншота, из чека или записанная вручную."""
    rows = s.execute(select(Transaction, ReceiptItem).outerjoin(
        ReceiptItem, ReceiptItem.transaction_id == Transaction.id).where(
        Transaction.user_id == user.id, Transaction.direction == "expense",
        (ReceiptItem.total_tiyin == total_tiyin) | (Transaction.amount_tiyin == total_tiyin),
    ).order_by(Transaction.id.desc())).all()
    for tx, item in rows:
        apart = abs((service.local_time(user, tx.happened_at).date() - day).days) if day else 0
        if tx.source == SOURCE:
            if item and item.quantity == quantity and service.same_product(item.name, name):
                return tx
        elif item and item.total_tiyin == total_tiyin:  # товар из кассового чека
            if apart <= 7 and service.similar(item.name, name) >= 0.5:
                return tx
        elif not item:  # запись вручную: сумма та же, а название человек писал сам
            first = tx.merchant.lower().split()[:1]
            if (day and apart <= 3) or (first and first[0][:4] in name.lower()):
                return tx
    return None


def in_uzum(s, user, amounts: list[int], day: date | None) -> list[Transaction]:
    """Обратный случай: чек прислали после скриншота. Какие покупки из чека уже записаны?"""
    if not amounts or not day:
        return []
    noon = at_noon(day, ZoneInfo(user.timezone))
    return list(s.scalars(select(Transaction).where(
        Transaction.user_id == user.id, Transaction.source == SOURCE,
        Transaction.amount_tiyin.in_(amounts),
        Transaction.happened_at.between(noon - timedelta(days=7), noon + timedelta(days=7)))))


@dataclass
class Purchase:
    name: str  # вместе с цветом и размером
    total_tiyin: int
    quantity: int
    day: date


def save(s, user, purchases: list[Purchase], qr=None) -> list[Transaction]:
    """Всё или ничего: одна покупка — одна трата со своей категорией."""
    saved = []
    try:
        for p in purchases:
            short = p.name.split(" (")[0]
            tx = Transaction(user_id=user.id, merchant=short, amount_tiyin=p.total_tiyin,
                             category=service.category_for(s, user, short), source=SOURCE,
                             happened_at=at_noon(p.day, ZoneInfo(user.timezone)))
            s.add(tx)
            s.flush()
            s.add(ReceiptItem(transaction_id=tx.id, name=p.name[:200], total_tiyin=p.total_tiyin,
                              quantity=p.quantity))
            saved.append(tx)
        if qr and saved and not service.find_receipt(s, user, qr):
            s.add(Receipt(user_id=user.id, transaction_id=saved[0].id, fiscal_key=qr.fiscal_key, url=qr.url))
        s.commit()
    except IntegrityError:
        s.rollback()
        raise
    return saved


@dataclass
class Entry:
    item: Item
    include: bool | None = None  # None — ещё не решили
    old: str = ""  # похожая запись, которая уже есть
    force: bool = False  # человек сказал: это другая покупка


_ids = itertools.count(1)


@dataclass
class Draft:
    entries: list[Entry] = field(default_factory=list)
    hidden: set[str] = field(default_factory=set)
    cut: int = 0
    repeated: int = 0
    qr: object = None
    id: int = field(default_factory=lambda: next(_ids))
    waiting: tuple[str, int] | None = None  # какое поле и какого товара человек сейчас пишет

    def add(self, screen: Screen) -> None:
        for item in screen.items:
            # Скриншоты при прокрутке перекрываются: тот же товар второй раз не берём
            twin = next((e.item for e in self.entries if e.item.price_tiyin == item.price_tiyin
                         and e.item.quantity == item.quantity
                         and (not e.item.order or not item.order or e.item.order == item.order)
                         and service.same_product(e.item.full_name, item.full_name)), None)
            if twin:
                self.repeated += 1
                twin.day, twin.order = twin.day or item.day, twin.order or item.order
                twin.status = item.status if item.delivered else twin.status or item.status
            else:
                self.entries.append(Entry(item))
        orders = {e.item.order for e in self.entries}
        self.hidden = {h for h in self.hidden | set(screen.hidden) if h not in orders}
        self.cut += screen.cut

    def refresh(self, s, user) -> None:
        for e in self.entries:
            if e.item.delivered and e.include is None:
                e.include = True
            total, e.old = e.item.total_tiyin, ""
            if total and not e.force and (tx := find_saved(
                    s, user, e.item.full_name, total, e.item.quantity, e.item.day)):
                e.old = f"{service.local_time(user, tx.happened_at):%d.%m.%Y}"

    @property
    def chosen(self) -> list[Entry]:
        return [e for e in self.entries if e.include and not e.old]

    @property
    def total_tiyin(self) -> int:
        return sum(e.item.total_tiyin or 0 for e in self.chosen)

    def question(self) -> tuple[str, int] | None:
        """О чём спросить дальше: статус, цена или дата. None — можно сохранять."""
        for i, e in enumerate(self.entries):
            if e.include is None and not e.old:
                return "status", i
        for i, e in enumerate(self.entries):
            if e in self.chosen and e.item.total_tiyin is None:
                return "each", i
        for i, e in enumerate(self.entries):
            if e in self.chosen and e.item.day is None:
                return "day", i
        return None

    def set_status(self, status: str, include: bool) -> None:
        for e in self.entries:
            if e.include is None and e.item.status == status:
                e.include = include

    def set_day(self, day: date) -> None:
        for e in self.chosen:
            e.item.day = e.item.day or day

    def use_receipt(self, totals: list[int], day: date, qr) -> int:
        """Дату берём из чека, если его суммы совпали с товарами. Заодно видно, что за цена."""
        left, matched = list(totals), 0
        for e in self.entries:
            i = e.item
            for amount, each in ((i.price_tiyin, False), (i.price_tiyin * i.quantity, True)):
                if amount in left:
                    left.remove(amount)
                    i.day, matched = day, matched + 1
                    if i.quantity > 1:
                        i.each = each
                    break
        if matched:
            self.qr = qr
        return matched

    def purchases(self) -> list[Purchase]:
        return [Purchase(e.item.full_name, e.item.total_tiyin, e.item.quantity, e.item.day)
                for e in self.chosen]


def describe(e: Entry) -> str:
    i = e.item
    price = fmt(i.total_tiyin if i.total_tiyin is not None else i.price_tiyin)
    if i.quantity > 1:
        price = f"{i.quantity} шт., {price}" + ("" if i.total_tiyin is not None else " (за штуку или за всё?)")
    day = f", {i.day:%d.%m.%Y}" if i.day else ""
    return f"{i.name[:90]}: {price}{day}"
