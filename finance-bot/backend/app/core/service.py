"""Все действия с данными. Каждый запрос ограничен user_id."""

import calendar
import csv
import io
import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from difflib import SequenceMatcher
from statistics import median
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.core import photos
from app.core.categories import CATEGORIES, INCOME, category_title, guess_category
from app.core.money import fmt
from app.core.receipt import ReceiptQr
from app.core.uzum import Product, search_url
from app.core.waste import find_waste
from app.db.models import Limit, Receipt, ReceiptItem, Rule, Transaction, User, UzumPrice, utcnow

SOURCES = {"manual": "Вручную", "receipt_photo": "Чек", "receipt_qr": "Чек",
           "uzum_market": "Uzum Market", "payme": "Payme"}
VERDICTS = {"need": "Нужно", "cheaper": "Можно было дешевле", "waste": "Зря"}


def get_user(s: Session, telegram_id: int) -> User | None:
    return s.scalar(select(User).where(User.telegram_id == telegram_id))


def give_consent(s: Session, telegram_id: int) -> User:
    user = get_user(s, telegram_id)
    if not user:
        user = User(telegram_id=telegram_id, timezone="Asia/Tashkent")
        s.add(user)
    user.consent_at = user.consent_at or utcnow()
    s.commit()
    return user


def delete_user(s: Session, user: User) -> None:
    user_id = user.id
    s.execute(delete(User).where(User.id == user_id))  # остальное удалит ON DELETE CASCADE
    s.commit()
    photos.remove_all(user_id)


def delete_tx(s: Session, tx: Transaction) -> None:
    """Запись удаляется вместе с товарами и фото чека."""
    files = list(s.scalars(select(Receipt.photo).where(Receipt.transaction_id == tx.id)))
    s.delete(tx)
    s.commit()
    for name in files:
        photos.remove(name)


class DuplicateReceipt(ValueError):
    pass


def find_receipt(s: Session, user: User, qr: ReceiptQr) -> Transaction | None:
    return s.scalar(select(Transaction).join(Receipt).where(
        Receipt.user_id == user.id, Receipt.fiscal_key.contains(qr.same_receipt, autoescape=True)))


def tx_source(qr: ReceiptQr | None, items) -> str:
    return "receipt_photo" if items else "receipt_qr" if qr else "manual"


def local_time(user: User, moment: datetime) -> datetime:
    return moment.replace(tzinfo=UTC).astimezone(ZoneInfo(user.timezone))


def today(user: User):
    return datetime.now(ZoneInfo(user.timezone)).date()


def _local_day(user: User, moment: datetime):
    return local_time(user, moment).date()


def find_repeat(s: Session, user: User, merchant: str, amount_tiyin: int,
                happened_at: datetime | None = None, direction: str = "expense",
                source: str = "manual") -> Transaction | None:
    """Похожая запись: то же название и сумма за тот же день, или та же сумма из другого
    источника (чек и запись вручную) в пределах суток. Решает человек, сами не объединяем."""
    at = happened_at or utcnow()
    day = timedelta(days=1)
    for t in s.scalars(select(Transaction).where(
            Transaction.user_id == user.id, Transaction.direction == direction,
            Transaction.amount_tiyin == amount_tiyin,
            Transaction.happened_at.between(at - day, at + day),
    ).order_by(Transaction.id.desc())):
        same_name = t.merchant.lower() == merchant.lower()
        if same_name and _local_day(user, t.happened_at) == _local_day(user, at):
            return t
        if direction == "expense" and t.source != source:
            return t
    return None


def repeat_text(user: User, t: Transaction) -> str:
    local = local_time(user, t.happened_at)
    return f"Похожая запись уже есть: «{t.merchant}», {fmt(t.amount_tiyin)}, {local:%d.%m}."


def category_for(s: Session, user: User, merchant: str) -> str:
    """Сначала то, что человек сам выбрал для этого названия, потом догадка по словам."""
    return s.scalar(select(Rule.category).where(
        Rule.user_id == user.id, Rule.merchant == merchant.lower())) or guess_category(merchant)


def pick_category(s: Session, user: User, merchant: str, names: list[str]) -> str:
    """Если название места ничего не говорит, смотрим на товары."""
    category = category_for(s, user, merchant)
    return guess_category(" ".join(names)) if category == "other" and names else category


def add_expense(s: Session, user: User, merchant: str, amount_tiyin: int,
                category: str | None = None, qr: ReceiptQr | None = None,
                items: list[tuple] = (),
                happened_at: datetime | None = None,
                direction: str = "expense", receipt: dict | None = None) -> Transaction:
    """items: название, сумма, количество, скидка. receipt: остальное с чека (фото, оплата…)."""
    if direction == "income":
        category = INCOME
    if not category:
        category = pick_category(s, user, merchant, [name for name, *_ in items])
    tx = Transaction(user_id=user.id, merchant=merchant, amount_tiyin=amount_tiyin,
                     category=category, direction=direction,
                     source="receipt_photo" if receipt and receipt.get("photo") else tx_source(qr, items))
    happened_at = happened_at if receipt else (qr and qr.happened_at) or happened_at
    if happened_at:
        tx.happened_at = happened_at
    s.add(tx)
    try:
        s.flush()
        if qr or receipt:
            s.add(Receipt(user_id=user.id, transaction_id=tx.id, fiscal_key=qr and qr.fiscal_key,
                          url=qr and qr.url, **(receipt or {"timed": bool(qr.happened_at)})))
        add_items(s, tx, items)
        s.commit()
    except IntegrityError:
        s.rollback()
        raise DuplicateReceipt from None
    return tx


def add_items(s: Session, tx: Transaction, items: list[tuple]) -> None:
    for item in items:  # по одному, чтобы порядок остался как на чеке
        name, amount, quantity, discount = (*item, 0)[:4]
        s.add(ReceiptItem(transaction_id=tx.id, name=name, total_tiyin=amount, quantity=quantity,
                          discount_tiyin=discount))
        s.flush()


def items_by_tx(s: Session, user: User, txs: list[Transaction],
                source: str = "receipt_photo") -> dict[int, list[ReceiptItem]]:
    result: dict[int, list[ReceiptItem]] = {}
    ids = [t.id for t in txs if t.source == source]
    for item in s.scalars(select(ReceiptItem).join(Transaction).where(
            Transaction.user_id == user.id, ReceiptItem.transaction_id.in_(ids))
            .order_by(ReceiptItem.id)):
        result.setdefault(item.transaction_id, []).append(item)
    return result


def last_receipt_items(s: Session, user: User) -> list[ReceiptItem]:
    tx = s.scalar(select(Transaction).where(
        Transaction.user_id == user.id, Transaction.source == "receipt_photo")
        .order_by(Transaction.id.desc()).limit(1))
    return items_by_tx(s, user, [tx]).get(tx.id, []) if tx else []


def get_item(s: Session, user: User, item_id: int) -> ReceiptItem | None:
    return s.scalar(select(ReceiptItem).join(Transaction).where(
        ReceiptItem.id == item_id, Transaction.user_id == user.id))


def similar(a: str, b: str) -> float:
    return SequenceMatcher(None, a.lower(), b.lower()).ratio()


def same_product(a: str, b: str) -> bool:
    """Фото одного чека читается чуть по-разному, но «1л» и «2л» — разные товары."""
    return re.findall(r"\d+", a) == re.findall(r"\d+", b) and similar(a, b) >= 0.85


def save_uzum_price(s: Session, user: User, item: ReceiptItem, product: Product) -> UzumPrice:
    name = item.name.lower()
    price = s.scalar(select(UzumPrice).where(UzumPrice.user_id == user.id, UzumPrice.name == name))
    if not price:
        price = UzumPrice(user_id=user.id, name=name)
        s.add(price)
    price.title, price.url = product.title, product.url
    price.price_tiyin, price.checked_at = product.price_tiyin, utcnow()
    s.commit()
    return price


def compare_items(s: Session, user: User, items: list[ReceiptItem]) -> list[dict]:
    """Цена за одну штуку (или килограмм) из чека и цена такого же товара на Uzum."""
    prices = list(s.scalars(select(UzumPrice).where(UzumPrice.user_id == user.id)))
    exact = {p.name: p for p in prices}
    result = []
    for item in items:
        name = item.name.lower()
        price = None if not item.total_tiyin else exact.get(name) or max(
            (p for p in prices if same_product(p.name, name)),
            key=lambda p: similar(p.name, name), default=None)
        unit = round(item.total_tiyin / (item.quantity or 1))
        result.append({
            "id": item.id, "name": item.name, "total_tiyin": item.total_tiyin,
            "quantity": item.quantity, "discount_tiyin": item.discount_tiyin, "unit_tiyin": unit, "search_url": search_url(item.name),
            "uzum": price and {
                "title": price.title, "url": price.url, "price_tiyin": price.price_tiyin,
                "checked_at": price.checked_at.replace(tzinfo=UTC)
                .astimezone(ZoneInfo(user.timezone)).isoformat(),
                "cheaper_tiyin": unit - price.price_tiyin,  # больше нуля: на Uzum дешевле
            },
        })
    return result


def uzum_findings(s: Session, user: User, txs: list[Transaction]) -> list[dict]:
    """Подсказки. В экономию не идут: чек уже мог попасть туда целиком, а доставка не учтена."""
    items = [i for group in items_by_tx(s, user, txs).values() for i in group]
    best = {}
    for row in compare_items(s, user, items):
        if row["uzum"] and row["uzum"]["cheaper_tiyin"] > 0:
            old = best.get(row["uzum"]["url"])
            if not old or row["unit_tiyin"] > old["unit_tiyin"]:
                best[row["uzum"]["url"]] = row
    rows = sorted(best.values(), key=lambda r: r["uzum"]["cheaper_tiyin"], reverse=True)[:5]
    return [{"kind": "uzum", "saving_tiyin": 0,
             "text": f"{r['name']}: вы платили {fmt(r['unit_tiyin'])}, "
                     f"на Uzum {fmt(r['uzum']['price_tiyin'])}"} for r in rows]


def get_tx(s: Session, user: User, tx_id: int) -> Transaction | None:
    return s.scalar(select(Transaction).where(
        Transaction.id == tx_id, Transaction.user_id == user.id))


def set_category(s: Session, user: User, tx: Transaction, category: str) -> None:
    tx.category = category
    key = tx.merchant.lower()
    rule = s.scalar(select(Rule).where(Rule.user_id == user.id, Rule.merchant == key))
    if rule:
        rule.category = category
    else:
        s.add(Rule(user_id=user.id, merchant=key, category=category))
    s.commit()


def set_direction(s: Session, user: User, tx: Transaction, direction: str) -> None:
    """Человек поправил нас: это доход, а не расход, или наоборот."""
    tx.direction = direction
    tx.verdict = None
    tx.category = INCOME if direction == "income" else guess_category(tx.merchant)
    s.commit()


def set_limit(s: Session, user: User, category: str, amount_tiyin: int) -> None:
    """Сумма 0 убирает лимит."""
    limit = s.scalar(select(Limit).where(Limit.user_id == user.id, Limit.category == category))
    if amount_tiyin == 0:
        if limit:
            s.delete(limit)
    elif limit:
        limit.amount_tiyin = amount_tiyin
    else:
        s.add(Limit(user_id=user.id, category=category, amount_tiyin=amount_tiyin))
    s.commit()


def shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    index = year * 12 + month - 1 + delta
    return index // 12, index % 12 + 1


def current_month(user: User) -> tuple[int, int]:
    now = datetime.now(ZoneInfo(user.timezone))
    return now.year, now.month


def month_expenses(s: Session, user: User, year: int, month: int) -> list[Transaction]:
    return [t for t in month_transactions(s, user, year, month) if t.direction == "expense"]


def month_transactions(s: Session, user: User, year: int, month: int) -> list[Transaction]:
    """Месяц считается по времени пользователя, в базе лежит UTC."""
    tz = ZoneInfo(user.timezone)
    start, end = (
        datetime(y, m, 1, tzinfo=tz).astimezone(UTC).replace(tzinfo=None)
        for y, m in ((year, month), shift_month(year, month, 1))
    )
    return list(s.scalars(select(Transaction).where(
        Transaction.user_id == user.id,
        Transaction.happened_at >= start, Transaction.happened_at < end,
    ).order_by(Transaction.happened_at.desc(), Transaction.id.desc())))


def tx_flags(s: Session, user: User, txs: list[Transaction]) -> dict[int, list[str]]:
    """Пометки: repeat — повтор за день, big — необычно большая трата."""
    if not txs:
        return {}
    window = timedelta(days=settings.big_days)
    around = list(s.scalars(select(Transaction).where(
        Transaction.user_id == user.id,
        Transaction.happened_at >= min(t.happened_at for t in txs) - window,
        Transaction.happened_at <= max(t.happened_at for t in txs) + timedelta(days=1))))

    def key(t: Transaction) -> tuple:
        return t.direction, t.merchant.lower(), t.amount_tiyin, _local_day(user, t.happened_at)
    same = Counter(map(key, around))
    result = {}
    for t in txs:
        flags = ["repeat"] if same[key(t)] > 1 else []
        if t.direction == "expense" and t.amount_tiyin >= settings.big_min_tiyin:
            past = [p.amount_tiyin for p in around
                    if p.direction == "expense" and p.category == t.category and p.id != t.id
                    and t.happened_at - window <= p.happened_at <= t.happened_at]
            if (len(past) >= settings.big_min_count
                    and t.amount_tiyin >= settings.big_times * median(past)):
                flags.append("big")
        result[t.id] = flags
    return result


def limit_status(s: Session, user: User, txs: list[Transaction]) -> list[dict]:
    result = []
    for limit in s.scalars(select(Limit).where(Limit.user_id == user.id).order_by(Limit.id)):
        spent = sum(t.amount_tiyin for t in txs if limit.category in ("total", t.category))
        result.append({
            "category": limit.category,
            "title": CATEGORIES.get(limit.category, "Весь месяц"),
            "limit_tiyin": limit.amount_tiyin,
            "spent_tiyin": spent,
            "percent": spent * 100 // limit.amount_tiyin,
        })
    return result


def limit_warnings(s: Session, user: User, tx: Transaction) -> list[dict]:
    """Лимиты, которые именно эта трата перевела через 80% или 100%."""
    result = []
    txs = month_expenses(s, user, *current_month(user))
    if tx.id not in {t.id for t in txs}:
        return []  # доход или трата прошлого месяца
    for item in limit_status(s, user, txs):
        if item["category"] not in ("total", tx.category):
            continue
        before = (item["spent_tiyin"] - tx.amount_tiyin) * 100 // item["limit_tiyin"]
        if any(before < level <= item["percent"] for level in (80, 100)):
            result.append(item)
    return result


def month_days(s: Session, user: User, year: int, month: int) -> dict:
    """Доходы и расходы по дням и сравнение с прошлым месяцем за столько же дней."""
    now = today(user)
    current = (year, month) == (now.year, now.month)
    last = now.day if current else calendar.monthrange(year, month)[1]
    days = [{"day": i, "income_tiyin": 0, "expense_tiyin": 0} for i in range(1, last + 1)]
    for t in month_transactions(s, user, year, month):
        # Запись «завтрашним» числом возможна из-за пояса телефона: относим к последнему дню
        day = min(local_time(user, t.happened_at).day, last)
        days[day - 1][f"{t.direction}_tiyin"] += t.amount_tiyin
    before = {"income": 0, "expense": 0}
    for t in month_transactions(s, user, *shift_month(year, month, -1)):
        if not current or local_time(user, t.happened_at).day <= last:
            before[t.direction] += t.amount_tiyin
    return {"days": days, "same_days": current,
            "before_income_tiyin": before["income"], "before_expense_tiyin": before["expense"]}


def saved_total(s: Session, user: User) -> int | None:
    """Доходы минус расходы за всё время. None, если доходов ещё не записано."""
    sums = dict(s.execute(select(Transaction.direction, func.sum(Transaction.amount_tiyin))
                          .where(Transaction.user_id == user.id)
                          .group_by(Transaction.direction)).all())
    return sums["income"] - sums.get("expense", 0) if sums.get("income") else None


def month_report(s: Session, user: User, year: int, month: int) -> dict:
    txs = month_expenses(s, user, year, month)
    income, income_before = (
        sum(t.amount_tiyin for t in month_transactions(s, user, *period) if t.direction == "income")
        for period in ((year, month), shift_month(year, month, -1)))
    history = [month_expenses(s, user, *shift_month(year, month, -i)) for i in (1, 2, 3)]
    now, before = Counter(), Counter()
    for counter, items in ((now, txs), (before, history[0])):
        for t in items:
            counter[t.category] += t.amount_tiyin
    findings = find_waste(txs, history) + uzum_findings(s, user, txs)
    return {
        "year": year,
        "month": month,
        "total_tiyin": sum(now.values()),
        "previous_tiyin": sum(before.values()),
        "income_tiyin": income,
        "previous_income_tiyin": income_before,
        "waste_tiyin": sum(t.amount_tiyin for t in txs if t.verdict == "waste"),
        "saving_tiyin": sum(f["saving_tiyin"] for f in findings),
        "categories": [
            {"code": c, "title": CATEGORIES[c], "amount_tiyin": a, "previous_tiyin": before[c]}
            for c, a in now.most_common()
        ],
        "findings": findings,
        "limits": limit_status(s, user, txs),
        "enough_history": all(history),
    }


def export_csv(s: Session, user: User) -> bytes:
    def safe(text: str) -> str:
        # Чтобы Excel не принял название за формулу
        return "'" + text if text.startswith(("=", "+", "-", "@", "\t")) else text

    out = io.StringIO()
    writer = csv.writer(out, delimiter=";")
    writer.writerow(["Дата", "Место", "Категория", "Сумма, сум", "Оценка", "Тип", "Источник"])
    tz = ZoneInfo(user.timezone)
    for t in s.scalars(select(Transaction).where(Transaction.user_id == user.id)
                       .order_by(Transaction.happened_at)):
        local = t.happened_at.replace(tzinfo=UTC).astimezone(tz)
        amount = f"{t.amount_tiyin // 100},{t.amount_tiyin % 100:02d}"
        writer.writerow([f"{local:%d.%m.%Y %H:%M}", safe(t.merchant), category_title(t.category),
                         amount, VERDICTS.get(t.verdict, ""),
                         "Доход" if t.direction == "income" else "Расход",
                         SOURCES.get(t.source, "")])
    return out.getvalue().encode("utf-8-sig")
