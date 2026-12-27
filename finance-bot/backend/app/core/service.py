"""Все действия с данными. Каждый запрос ограничен user_id."""

import csv
import io
from collections import Counter
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.categories import CATEGORIES, guess_category
from app.core.receipt import ReceiptQr
from app.core.waste import find_waste
from app.db.models import Limit, Receipt, ReceiptItem, Rule, Transaction, User, utcnow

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
    s.execute(delete(User).where(User.id == user.id))  # остальное удалит ON DELETE CASCADE
    s.commit()


class DuplicateReceipt(ValueError):
    pass


def find_receipt(s: Session, user: User, qr: ReceiptQr) -> Transaction | None:
    return s.scalar(select(Transaction).join(Receipt).where(
        Receipt.user_id == user.id, Receipt.fiscal_key == qr.fiscal_key))


def add_expense(s: Session, user: User, merchant: str, amount_tiyin: int,
                category: str | None = None, qr: ReceiptQr | None = None,
                items: list[tuple[str, int]] = (),
                happened_at: datetime | None = None) -> Transaction:
    if not category:
        category = s.scalar(select(Rule.category).where(
            Rule.user_id == user.id, Rule.merchant == merchant.lower()
        )) or guess_category(merchant)
        if category == "other" and items:
            category = guess_category(" ".join(name for name, _ in items))
    tx = Transaction(user_id=user.id, merchant=merchant, amount_tiyin=amount_tiyin,
                     category=category, source="receipt_photo" if items else "receipt_qr" if qr else "manual")
    happened_at = (qr and qr.happened_at) or happened_at
    if happened_at:
        tx.happened_at = happened_at
    s.add(tx)
    try:
        s.flush()
        if qr:
            s.add(Receipt(user_id=user.id, transaction_id=tx.id, fiscal_key=qr.fiscal_key,
                          url=qr.url))
        s.add_all(ReceiptItem(transaction_id=tx.id, name=name, total_tiyin=amount)
                  for name, amount in items)
        s.commit()
    except IntegrityError:
        s.rollback()
        raise DuplicateReceipt from None
    return tx


def items_by_tx(s: Session, user: User, txs: list[Transaction]) -> dict[int, list[ReceiptItem]]:
    result: dict[int, list[ReceiptItem]] = {}
    ids = [t.id for t in txs if t.source == "receipt_photo"]
    for item in s.scalars(select(ReceiptItem).join(Transaction).where(
            Transaction.user_id == user.id, ReceiptItem.transaction_id.in_(ids))
            .order_by(ReceiptItem.id)):
        result.setdefault(item.transaction_id, []).append(item)
    return result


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
    """Месяц считается по времени пользователя, в базе лежит UTC."""
    tz = ZoneInfo(user.timezone)
    start, end = (
        datetime(y, m, 1, tzinfo=tz).astimezone(UTC).replace(tzinfo=None)
        for y, m in ((year, month), shift_month(year, month, 1))
    )
    return list(s.scalars(select(Transaction).where(
        Transaction.user_id == user.id, Transaction.direction == "expense",
        Transaction.happened_at >= start, Transaction.happened_at < end,
    ).order_by(Transaction.happened_at.desc(), Transaction.id.desc())))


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
    for item in limit_status(s, user, month_expenses(s, user, *current_month(user))):
        if item["category"] not in ("total", tx.category):
            continue
        before = (item["spent_tiyin"] - tx.amount_tiyin) * 100 // item["limit_tiyin"]
        if any(before < level <= item["percent"] for level in (80, 100)):
            result.append(item)
    return result


def month_report(s: Session, user: User, year: int, month: int) -> dict:
    txs = month_expenses(s, user, year, month)
    history = [month_expenses(s, user, *shift_month(year, month, -i)) for i in (1, 2, 3)]
    now, before = Counter(), Counter()
    for counter, items in ((now, txs), (before, history[0])):
        for t in items:
            counter[t.category] += t.amount_tiyin
    findings = find_waste(txs, history)
    return {
        "year": year,
        "month": month,
        "total_tiyin": sum(now.values()),
        "previous_tiyin": sum(before.values()),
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
    writer.writerow(["Дата", "Место", "Категория", "Сумма, сум", "Оценка"])
    tz = ZoneInfo(user.timezone)
    for t in s.scalars(select(Transaction).where(Transaction.user_id == user.id)
                       .order_by(Transaction.happened_at)):
        local = t.happened_at.replace(tzinfo=UTC).astimezone(tz)
        amount = f"{t.amount_tiyin // 100},{t.amount_tiyin % 100:02d}"
        writer.writerow([f"{local:%d.%m.%Y %H:%M}", safe(t.merchant), CATEGORIES[t.category],
                         amount, VERDICTS.get(t.verdict, "")])
    return out.getvalue().encode("utf-8-sig")
