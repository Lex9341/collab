from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Literal

from aiogram.utils.web_app import safe_parse_webapp_init_data
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import AwareDatetime, BaseModel, Field

from app.config import settings
from app.core import purchases, service
from app.core.categories import CATEGORIES
from app.core.money import MAX_TIYIN
from app.core.ocr import MAX_BYTES, BadPhoto, read_photo
from app.core.orders import NotOrders, read_orders
from app.core.ratelimit import RateLimit
from app.core.receipt import ReceiptQr, parse_qr

router = APIRouter(prefix="/api")
limiter = RateLimit(settings.requests_per_minute * 2)
photo_limiter = RateLimit(12)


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


class Item(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    total_tiyin: int = Field(gt=0, le=MAX_TIYIN)
    quantity: float = Field(1, gt=0, le=100_000, allow_inf_nan=False)


class NewTx(BaseModel):
    merchant: str = Field(min_length=1, max_length=200)
    amount_tiyin: int = Field(gt=0, le=MAX_TIYIN)
    category: CategoryCode | None = None
    qr: str | None = Field(None, max_length=500)
    items: list[Item] = Field([], max_length=100)
    happened_at: AwareDatetime | None = None
    direction: Literal["expense", "income"] = "expense"
    repeat_ok: bool = False  # человек подтвердил, что это не повтор


class ScannedQr(BaseModel):
    qr: str = Field(max_length=500)


class PatchTx(BaseModel):
    category: CategoryCode | None = None
    verdict: Literal["need", "cheaper", "waste"] | None = None


class NewLimit(BaseModel):
    category: CategoryCode | Literal["total"]
    amount_tiyin: int = Field(ge=0, le=MAX_TIYIN)


def tx_json(t) -> dict:
    return {
        "id": t.id, "merchant": t.merchant, "amount_tiyin": t.amount_tiyin,
        "category": t.category, "source": t.source, "direction": t.direction, "verdict": t.verdict,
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
    txs = service.month_transactions(s, user, year, number)
    flags = service.tx_flags(s, user, txs)
    items = service.items_by_tx(s, user, txs)
    # У покупок Uzum сравнивать цену не с чем, показываем только цвет, размер и количество
    bought = service.items_by_tx(s, user, txs, purchases.SOURCE)
    return service.month_report(s, user, year, number) | {
        "transactions": [tx_json(t) | {"flags": flags[t.id], "items": [
            *service.compare_items(s, user, items.get(t.id, [])),
            *({"name": i.name, "total_tiyin": i.total_tiyin, "quantity": i.quantity}
              for i in bought.get(t.id, [])),
        ]} for t in txs],
        "all_categories": CATEGORIES,
        "saved_tiyin": service.saved_total(s, user),
        **service.month_days(s, user, year, number),
    }


def read_qr(text: str) -> ReceiptQr:
    qr = parse_qr(text)
    if not qr:
        raise HTTPException(400, "Это не фискальный чек налоговой. Добавьте трату вручную.")
    return qr


@router.post("/receipts/check")
def check_receipt(body: ScannedQr, s: Session, user: User):
    qr = read_qr(body.qr)
    if service.find_receipt(s, user, qr):
        raise HTTPException(409, "Этот чек уже добавлен")
    happened = qr.happened_at and qr.happened_at.replace(tzinfo=UTC).isoformat()
    return {"url": qr.url, "happened_at": happened, "number": qr.number}


async def read_picture(request: Request, user) -> bytes:
    """Картинка только в памяти: на диск и в логи она не попадает."""
    if not photo_limiter.allow(user.telegram_id):
        raise HTTPException(429, "Не больше 12 фото в минуту")
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_BYTES:
            raise HTTPException(413, "Фото больше 10 МБ")
    return bytes(data)


@router.post("/receipts/photo")
async def receipt_photo(request: Request, s: Session, user: User):
    data = await read_picture(request, user)
    try:
        photo = await run_in_threadpool(read_photo, data)
    except BadPhoto as error:
        raise HTTPException(400, str(error)) from None
    if photo.qr and service.find_receipt(s, user, photo.qr):
        raise HTTPException(409, "Этот чек уже добавлен")
    if not photo.items and not photo.total_tiyin and not photo.qr:
        raise HTTPException(400, "Не разобрал чек. Снимите его ровно, при хорошем свете, "
                                 "чтобы он занимал весь кадр.")
    return {
        "shop": photo.shop, "total_tiyin": photo.total_tiyin, "matches": photo.matches,
        "guessed": photo.guessed,
        "items": [i._asdict() for i in photo.items],
        "happened_at": photo.happened_at and photo.happened_at.replace(tzinfo=UTC).isoformat(),
        "qr": photo.qr and photo.qr.url, "url": photo.qr and photo.qr.url,
        "number": photo.qr and photo.qr.number,
    }


class Bought(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    total_tiyin: int = Field(gt=0, le=MAX_TIYIN)
    quantity: int = Field(1, gt=0, le=999)
    day: date
    repeat_ok: bool = False  # человек подтвердил, что это другая покупка


class NewPurchases(BaseModel):
    items: list[Bought] = Field(min_length=1, max_length=100)
    qr: str | None = Field(None, max_length=500)


@router.post("/uzum/read")
async def uzum_read(request: Request, s: Session, user: User):
    """Скриншот «Мои заказы» или электронный чек к нему. Ничего не записывает."""
    data = await read_picture(request, user)
    try:
        if not data.lstrip().startswith(b"%PDF"):
            screen = await run_in_threadpool(read_orders, data)
            result = []
            for i in screen.items:
                old = next((tx for total in {i.price_tiyin, i.price_tiyin * i.quantity} if (
                    tx := purchases.find_saved(s, user, i.full_name, total, i.quantity, i.day))), None)
                result.append({
                    "name": i.name, "details": i.details, "price_tiyin": i.price_tiyin,
                    "quantity": i.quantity, "status": i.status, "delivered": i.delivered,
                    "day": i.day, "order": i.order, "unsure": i.unsure,
                    "old": old and service.local_time(user, old.happened_at).date()})
            return {"items": result, "hidden": screen.hidden, "cut": screen.cut, "receipt": None}
        photo = await run_in_threadpool(read_photo, data)
    except NotOrders as error:
        raise HTTPException(400, str(error) or "Не вижу здесь заказов. Нужен экран «Мои заказы» "
                                               "из Uzum Market.") from None
    except BadPhoto as error:
        raise HTTPException(400, str(error)) from None
    if not photo.happened_at:
        raise HTTPException(400, "Не нашёл дату в этом чеке")
    return {"items": [], "hidden": [], "cut": 0, "receipt": {
        "day": service.local_time(user, photo.happened_at).date(),
        "totals": [i.total_tiyin for i in photo.items] or [photo.total_tiyin or 0],
        "qr": photo.qr and photo.qr.url}}


@router.post("/uzum/purchases", status_code=201)
def uzum_save(body: NewPurchases, s: Session, user: User):
    qr = read_qr(body.qr) if body.qr else None
    for i in body.items:
        if i.day > service.today(user):
            raise HTTPException(400, "Дата покупки в будущем")
        if not i.repeat_ok and purchases.find_saved(s, user, i.name, i.total_tiyin, i.quantity, i.day):
            raise HTTPException(428, f"«{i.name[:60]}» уже записано. Отметьте, что это другая покупка, "
                                     "или уберите из списка.")
    saved = purchases.save(s, user, [
        purchases.Purchase(" ".join(i.name.split()) or "Товар", i.total_tiyin, i.quantity, i.day)
        for i in body.items], qr)
    return {"saved": len(saved)}


@router.post("/transactions", status_code=201)
def create(body: NewTx, s: Session, user: User):
    name = " ".join(body.merchant.split()) or "Без названия"
    qr = read_qr(body.qr) if body.qr else None
    happened = body.happened_at and body.happened_at.astimezone(UTC).replace(tzinfo=None)
    if happened and happened > datetime.now(UTC).replace(tzinfo=None) + timedelta(days=1):
        raise HTTPException(400, "Дата покупки в будущем")
    if body.direction == "income" and (qr or body.items or body.category):
        raise HTTPException(400, "У дохода не бывает чека и категории")
    if qr and service.find_receipt(s, user, qr):
        raise HTTPException(409, "Этот чек уже добавлен")
    if not body.repeat_ok and (old := service.find_repeat(
            s, user, name, body.amount_tiyin, (qr and qr.happened_at) or happened,
            body.direction, service.tx_source(qr, body.items))):
        raise HTTPException(428, service.repeat_text(user, old) + " Всё равно записать?")
    try:
        return tx_json(service.add_expense(
            s, user, name, body.amount_tiyin, body.category, qr,
            [(i.name, i.total_tiyin, i.quantity) for i in body.items], happened, body.direction))
    except service.DuplicateReceipt:
        raise HTTPException(409, "Этот чек уже добавлен") from None


@router.patch("/transactions/{tx_id}")
def patch(tx_id: int, body: PatchTx, s: Session, user: User):
    tx = find_tx(s, user, tx_id)
    if tx.direction == "income":
        raise HTTPException(400, "У дохода нет категории и оценки")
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
