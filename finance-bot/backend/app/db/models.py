from datetime import UTC, datetime

from sqlalchemy import JSON, BigInteger, Float, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    """Время в базе всегда UTC, без пометки пояса."""
    return datetime.now(UTC).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Tashkent")
    consent_at: Mapped[datetime | None]


class Transaction(Base):
    __tablename__ = "transactions"
    __table_args__ = (Index("ix_transactions_user_time", "user_id", "happened_at"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    source: Mapped[str] = mapped_column(String(20), default="manual")
    direction: Mapped[str] = mapped_column(String(10), default="expense")
    amount_tiyin: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3), default="UZS")
    happened_at: Mapped[datetime] = mapped_column(default=utcnow)
    merchant: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(20))
    verdict: Mapped[str | None] = mapped_column(String(10))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Receipt(Base):
    """Отсканированный чек. Один чек нельзя добавить дважды."""

    __tablename__ = "receipts"
    __table_args__ = (UniqueConstraint("user_id", "fiscal_key"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    transaction_id: Mapped[int] = mapped_column(ForeignKey("transactions.id", ondelete="CASCADE"))
    fiscal_key: Mapped[str | None] = mapped_column(String(200))  # None, если QR не прочитался
    url: Mapped[str | None] = mapped_column(String(300))
    discount_tiyin: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    payment: Mapped[str] = mapped_column(String(10), default="", server_default="")
    timed: Mapped[bool] = mapped_column(default=False, server_default="0")  # время с чека, а не полдень
    photo: Mapped[str] = mapped_column(String(100), default="", server_default="")
    photo_hash: Mapped[str] = mapped_column(String(64), default="", server_default="")


class ReceiptDraft(Base):
    """Прочитанный, но ещё не сохранённый чек. Лежит в базе, поэтому переживает перезапуск."""

    __tablename__ = "receipt_drafts"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    # Заполнено, когда исправляют уже сохранённый чек
    transaction_id: Mapped[int | None] = mapped_column(ForeignKey("transactions.id", ondelete="CASCADE"))
    data: Mapped[dict] = mapped_column(JSON)
    photo: Mapped[str] = mapped_column(String(100), default="")
    photo_hash: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class ReceiptItem(Base):
    __tablename__ = "receipt_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    transaction_id: Mapped[int] = mapped_column(
        ForeignKey("transactions.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    total_tiyin: Mapped[int] = mapped_column(BigInteger)  # за всё количество; 0 — цена не видна
    quantity: Mapped[float] = mapped_column(Float, default=1, server_default="1")
    discount_tiyin: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")  # уже вычтена


class UzumPrice(Base):
    """Такой же товар на Uzum Market, который нашёл сам пользователь."""

    __tablename__ = "uzum_prices"
    __table_args__ = (UniqueConstraint("user_id", "name"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(200))  # название из чека, маленькими буквами
    title: Mapped[str] = mapped_column(String(200))
    url: Mapped[str] = mapped_column(String(500))
    price_tiyin: Mapped[int] = mapped_column(BigInteger)
    checked_at: Mapped[datetime] = mapped_column(default=utcnow)


class Rule(Base):
    """Категория, которую пользователь сам выбрал для этого места."""

    __tablename__ = "rules"
    __table_args__ = (UniqueConstraint("user_id", "merchant"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    merchant: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(20))


class Limit(Base):
    """Лимит на каждый месяц. category = "total" означает общий лимит."""

    __tablename__ = "limits"
    __table_args__ = (UniqueConstraint("user_id", "category"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    category: Mapped[str] = mapped_column(String(20))
    amount_tiyin: Mapped[int] = mapped_column(BigInteger)


class Goal(Base):
    """На что человек копит. Одна цель на человека."""

    __tablename__ = "goals"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    title: Mapped[str] = mapped_column(String(100))
    amount_tiyin: Mapped[int] = mapped_column(BigInteger)
