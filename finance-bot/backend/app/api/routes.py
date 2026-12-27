from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from aiogram.utils.web_app import safe_parse_webapp_init_data
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.config import settings
from app.core import service
from app.core.categories import CATEGORIES
from app.core.money import MAX_TIYIN
from app.core.ratelimit import RateLimit

router = APIRouter(prefix="/api")
limiter = RateLimit(settings.requests_per_minute * 2)


def telegram_id(authorization: Annotated[str, Header()] = "") -> int:
    """Верим только подписи Telegram, а не id из запроса."""
    try:
        if not settings.bot_token:
            raise ValueError
        data = safe_parse_webapp_init_data(settings.bot_token, authorization.removeprefix("tma "))
        age = datetime.now(UTC) - data.auth_date
        if not data.user or age > timedelta(seconds=settings.init_data_max_age):
            raise ValueError
    except ValueError:
        raise HTTPException(401, "Откройте приложение заново из Telegram") from None
    if not limiter.allow(data.user.id):
        raise HTTPException(429, "Слишком много запросов, подождите минуту")
    return data.user.id


def get_session(request: Request):
    with request.app.state.sessions() as s:
        yield s


Session = Annotated[object, Depends(get_session)]


def current_user(s: Session, tg_id: Annotated[int, Depends(telegram_id)]):
    user = service.get_user(s, tg_id)
    if not user or not user.consent_at:
        raise HTTPException(403, "Нужно согласие")
    return user


User = Annotated[object, Depends(current_user)]
CategoryCode = Literal[tuple(CATEGORIES)]


class NewTx(BaseModel):
    merchant: str = Field(min_length=1, max_length=200)
    amount_tiyin: int = Field(gt=0, le=MAX_TIYIN)
    category: CategoryCode | None = None


class PatchTx(BaseModel):
    category: CategoryCode | None = None
    verdict: Literal["need", "cheaper", "waste"] | None = None


class NewLimit(BaseModel):
    category: CategoryCode | Literal["total"]
    amount_tiyin: int = Field(ge=0, le=MAX_TIYIN)


def tx_json(t) -> dict:
    return {
        "id": t.id, "merchant": t.merchant, "amount_tiyin": t.amount_tiyin,
        "category": t.category, "verdict": t.verdict,
        "happened_at": t.happened_at.replace(tzinfo=UTC).isoformat(),
    }


def find_tx(s, user, tx_id: int):
    tx = service.get_tx(s, user, tx_id)
    if not tx:
        raise HTTPException(404, "Запись не найдена")
    return tx


@router.post("/consent", status_code=204)
def consent(s: Session, tg_id: Annotated[int, Depends(telegram_id)]):
    service.give_consent(s, tg_id)


@router.get("/month")
def month(s: Session, user: User, offset: Annotated[int, Query(ge=-120, le=0)] = 0):
    year, number = service.shift_month(*service.current_month(user), offset)
    return service.month_report(s, user, year, number) | {
        "transactions": [tx_json(t) for t in service.month_expenses(s, user, year, number)],
        "all_categories": CATEGORIES,
    }


@router.post("/transactions", status_code=201)
def create(body: NewTx, s: Session, user: User):
    name = " ".join(body.merchant.split()) or "Без названия"
    return tx_json(service.add_expense(s, user, name, body.amount_tiyin, body.category))


@router.patch("/transactions/{tx_id}")
def patch(tx_id: int, body: PatchTx, s: Session, user: User):
    tx = find_tx(s, user, tx_id)
    if "verdict" in body.model_fields_set:
        tx.verdict = body.verdict
        s.commit()
    if body.category:
        service.set_category(s, user, tx, body.category)
    return tx_json(tx)


@router.delete("/transactions/{tx_id}", status_code=204)
def remove(tx_id: int, s: Session, user: User):
    s.delete(find_tx(s, user, tx_id))
    s.commit()


@router.put("/limits", status_code=204)
def limits(body: NewLimit, s: Session, user: User):
    service.set_limit(s, user, body.category, body.amount_tiyin)


@router.delete("/me", status_code=204)
def delete_me(s: Session, user: User):
    service.delete_user(s, user)
