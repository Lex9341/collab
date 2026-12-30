from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Literal

from aiogram.utils.web_app import safe_parse_webapp_init_data
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import AwareDatetime, BaseModel, Field

from app import backup
from app.config import settings
from app.core import insight, payme, photos, purchases, receipts, service
from app.core.categories import CATEGORIES
from app.core.money import MAX_TIYIN, fmt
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


class NewGoal(BaseModel):
    title: str = Field("", max_length=100)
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
        "budget": insight.daily_budget(s, user),  # всегда про сегодня
        "goal": insight.goal_status(s, user),
        "copied_at": backup.last_copy(),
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
    if same := service.find_receipt(s, user, qr):
        raise same_receipt(user, same)
    return card_json(receipts.Card(qr=qr.url, happened_at=qr.happened_at.isoformat() if qr.happened_at else ""))


async def read_picture(request: Request, user) -> bytes:
    """Картинка только в памяти: в логи она не попадает, на диск пишем лишь фото чеков."""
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
    if not photo.items and not photo.total_tiyin and not photo.qr:
        raise HTTPException(400, "Не разобрал чек. Снимите его ровно, при хорошем свете, "
                                 "чтобы он занимал весь кадр.")
    card = receipts.from_photo(photo)
    if same := receipts.find_same(s, user, card, photos.digest(data)):
        # Сохранили без фото: приложение предложит добавить это
        draft = receipts.new_draft(s, user, card, data).id if receipts.can_attach(s, user, same) else None
        raise HTTPException(409, {"text": same_receipt(user, same).detail, "id": same.id, "draft": draft})
    return card_json(card) | {"draft": receipts.new_draft(s, user, card, data).id}


def same_receipt(user, tx) -> HTTPException:
    text = "Этот чек уже сохранён"
    if tx:
        text += f": «{tx.merchant[:60]}», {fmt(tx.amount_tiyin)}, {service.local_time(user, tx.happened_at):%d.%m.%Y}"
    return HTTPException(409, text)


def card_json(card: receipts.Card) -> dict:
    link = card.link
    return {
        "shop": card.shop, "total_tiyin": card.total_tiyin, "discount_tiyin": card.discount_tiyin,
        "payment": card.payment, "happened_at": card.at and card.at.replace(tzinfo=UTC).isoformat(),
        "timed": card.timed, "category": card.category, "doubts": card.doubts,
        "items": [vars(i) for i in card.items],
        "qr": link and link.url, "url": link and link.url, "number": link and link.number,
    }


class CardItem(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    total_tiyin: int = Field(ge=0, le=MAX_TIYIN)  # 0: цены не видно
    quantity: float = Field(1, gt=0, le=100_000, allow_inf_nan=False)
    discount_tiyin: int = Field(0, ge=0, le=MAX_TIYIN)
    doubt: Literal["", "price", "quantity", "computed"] = ""


class CardBody(BaseModel):
    shop: str = Field("", max_length=200)
    total_tiyin: int = Field(gt=0, le=MAX_TIYIN)
    discount_tiyin: int = Field(0, ge=0, le=MAX_TIYIN)
    payment: Literal["", "card", "cash", "mixed"] = ""
    happened_at: AwareDatetime
    timed: bool = True
    category: CategoryCode | Literal[""] = ""
    items: list[CardItem] = Field([], max_length=100)
    doubts: list[Literal["shop", "day", "total", "discount"]] = Field([], max_length=10)
    qr: str | None = Field(None, max_length=500)
    draft: int | None = None
    accept: bool = False  # человек видел всё, о чём мы предупредили, и согласен

    def card(self) -> receipts.Card:
        happened = self.happened_at.astimezone(UTC).replace(tzinfo=None)
        if happened > datetime.now(UTC).replace(tzinfo=None) + timedelta(days=1):
            raise HTTPException(400, "Дата покупки в будущем")
        if happened.year < 2000:
            raise HTTPException(400, "Проверьте дату покупки")
        card = receipts.Card(
            shop=" ".join(self.shop.split()), total_tiyin=self.total_tiyin,
            discount_tiyin=self.discount_tiyin, payment=self.payment, happened_at=happened.isoformat(),
            timed=self.timed, category=self.category, qr=read_qr(self.qr).url if self.qr else "",
            items=[receipts.Item(" ".join(i.name.split()) or "Товар", i.total_tiyin, i.quantity,
                                 i.discount_tiyin, i.doubt) for i in self.items], doubts=list(self.doubts))
        card.unknown = receipts.missing(card)
        return card


def saved_json(s, user, tx, title: str) -> dict:
    return tx_json(tx) | {"text": receipts.saved_text(s, user, tx, title)}


@router.post("/receipts", status_code=201)
def save_receipt(body: CardBody, s: Session, user: User):
    card = body.card()
    draft = receipts.get_draft(s, user, body.draft) if body.draft else None
    if body.draft and (not draft or draft.transaction_id):
        raise HTTPException(410, "Этот чек уже обработан")
    if same := receipts.find_same(s, user, card, draft.photo_hash if draft else ""):
        raise same_receipt(user, same)
    if not body.accept:
        notes = receipts.concerns(s, user, card) + ([] if card.shop else ["Магазин не указан."])
        if notes:
            raise HTTPException(428, "Проверьте:\n" + "\n".join(notes[:6])
                                + (f"\n…и ещё {len(notes) - 6}" if len(notes) > 6 else "") + "\n\nСохранить так?")
    try:
        return saved_json(s, user, receipts.save(s, user, card, draft), "Сохранено")
    except receipts.SameReceipt as error:
        raise same_receipt(user, error.tx) from None
    except receipts.Gone:
        raise HTTPException(410, "Этот чек уже обработан") from None


@router.get("/receipts")
def receipt_list(s: Session, user: User, q: Annotated[str, Query(max_length=100)] = "", day: date | None = None):
    """История чеков. Ищем по магазину, товару и дате."""
    return {
        "items": [tx_json(t) | {"hits": [{"name": i.name, "total_tiyin": i.total_tiyin} for i in hits[:3]]}
                  for t, hits in receipts.history(s, user, q, day)[:300]],
        "drafts": [card_json(receipts.Card.load(d.data)) | {"draft": d.id} for d in receipts.drafts(s, user)],
    }


@router.delete("/receipts/drafts/{draft_id}", status_code=204)
def cancel_draft(draft_id: int, s: Session, user: User):
    if (draft := receipts.get_draft(s, user, draft_id)) and not draft.transaction_id:
        receipts.drop_draft(s, draft)


def find_saved_receipt(s, user, tx_id: int):
    tx = find_tx(s, user, tx_id)
    if tx.source not in receipts.SOURCES:
        raise HTTPException(404, "Чек не найден")
    return tx


@router.get("/receipts/{tx_id}")
def open_receipt(tx_id: int, s: Session, user: User):
    tx = find_saved_receipt(s, user, tx_id)
    receipt = receipts.get_receipt(s, user, tx)
    has = receipt and photos.path(receipt.photo)
    return card_json(receipts.from_tx(s, user, tx)) | {
        "id": tx.id, "photo": photos.media_type(receipt.photo) if has else None}


@router.put("/receipts/{tx_id}")
def edit_receipt(tx_id: int, body: CardBody, s: Session, user: User):
    """Сначала показываем, что изменится. Записываем, только когда человек согласился."""
    tx, card = find_saved_receipt(s, user, tx_id), body.card()
    card.qr = receipts.from_tx(s, user, tx).qr  # номер чека не меняется
    diff = receipts.changes(user, receipts.from_tx(s, user, tx), card)
    if not diff:
        return saved_json(s, user, tx, "Ничего не поменялось")
    if not body.accept:
        notes = receipts.concerns(s, user, card, tx)
        raise HTTPException(428, "Изменить чек?\n" + "\n".join(diff[:6])
                            + (f"\n…и ещё {len(diff) - 6}" if len(diff) > 6 else "")
                            + ("\n\nПроверьте:\n" + "\n".join(notes) if notes else ""))
    try:
        return saved_json(s, user, receipts.change(s, user, tx, card), "Изменено")
    except receipts.SameReceipt as error:
        raise same_receipt(user, error.tx) from None


def send_photo(name: str) -> FileResponse:
    file = photos.path(name)
    if not file:
        raise HTTPException(404, "Фото к этому чеку нет")
    return FileResponse(file, media_type=photos.media_type(name), headers={
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/receipts/{tx_id}/photo")
def receipt_file(tx_id: int, s: Session, user: User):
    receipt = receipts.get_receipt(s, user, find_saved_receipt(s, user, tx_id))
    return send_photo(receipt.photo if receipt else "")


class Attach(BaseModel):
    draft: int


@router.post("/receipts/{tx_id}/photo", status_code=204)
def attach_photo(tx_id: int, body: Attach, s: Session, user: User):
    """Добавить фото к сохранённому чеку. Товары и суммы не меняются."""
    tx = find_saved_receipt(s, user, tx_id)
    draft = receipts.get_draft(s, user, body.draft)
    if not draft or draft.transaction_id:
        raise HTTPException(410, "Это фото уже обработано")
    same = receipts.find_same(s, user, receipts.Card.load(draft.data), draft.photo_hash)
    if not same or same.id != tx.id:
        raise HTTPException(409, "Это фото другого чека")
    if not receipts.can_attach(s, user, tx):
        receipts.drop_draft(s, draft)
        raise HTTPException(409, "К этому чеку фото уже есть")
    try:
        receipts.attach(s, user, tx, draft)
    except receipts.Gone:
        raise HTTPException(409, "К этому чеку фото уже есть") from None


@router.get("/receipts/drafts/{draft_id}/photo")
def draft_file(draft_id: int, s: Session, user: User):
    draft = receipts.get_draft(s, user, draft_id)
    return send_photo(draft.photo if draft else "")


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


class Paid(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    amount_tiyin: int = Field(gt=0, le=MAX_TIYIN)
    direction: Literal["expense", "income"]
    at: datetime  # местное время, как на экране
    timed: bool = True
    kind: str = Field("", max_length=100)
    repeat_ok: bool = False


class NewPayments(BaseModel):
    items: list[Paid] = Field(min_length=1, max_length=100)


@router.post("/payme/read")
async def payme_read(request: Request, s: Session, user: User):
    """Экран Payme. Ничего не записывает."""
    data = await read_picture(request, user)
    try:
        found = await run_in_threadpool(payme.read_payments, data, service.today(user))
    except payme.NotPayments:
        raise HTTPException(400, "Не вижу здесь платежей. Нужен экран Payme: «История транзакций», "
                                 "открытый платёж или квитанция.") from None
    except BadPhoto as error:
        raise HTTPException(400, str(error)) from None
    result = []
    for p in found.items:
        old = payme.find_saved(s, user, p)
        result.append({
            "name": p.name, "amount_tiyin": p.amount_tiyin, "direction": p.direction, "at": p.at,
            "timed": p.timed, "kind": p.kind, "ask": p.ask,
            "old": old and service.local_time(user, old.happened_at).date()})
    return {"items": result, "cut": found.cut}


@router.post("/payme/payments", status_code=201)
def payme_save(body: NewPayments, s: Session, user: User):
    ready = []
    for i in body.items:
        p = payme.Payment(" ".join(i.name.split()) or "Платёж", i.amount_tiyin, i.direction,
                          i.at.replace(tzinfo=None, second=0, microsecond=0), i.kind, timed=i.timed)
        if p.at.date() > service.today(user):
            raise HTTPException(400, "Дата платежа в будущем")
        if p.at.year < 2000:
            raise HTTPException(400, "Проверьте дату платежа")
        if not i.repeat_ok and payme.find_saved(s, user, p):
            raise HTTPException(428, f"«{p.name[:60]}» уже записано. Отметьте, что это другой платёж, "
                                     "или уберите из списка.")
        ready.append(p)
    return {"saved": len(payme.save(s, user, ready))}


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
    service.delete_tx(s, find_tx(s, user, tx_id))


@router.put("/limits", status_code=204)
def limits(body: NewLimit, s: Session, user: User):
    service.set_limit(s, user, body.category, body.amount_tiyin)


@router.put("/goal", status_code=204)
def goal(body: NewGoal, s: Session, user: User):
    insight.set_goal(s, user, " ".join(body.title.split()) or "Накопить", body.amount_tiyin)


@router.get("/report")
def report(s: Session, user: User, period: Literal["day", "week", "month"] = "week",
           offset: Annotated[int, Query(ge=-400, le=0)] = 0):
    return insight.period_report(s, user, period, offset)


@router.delete("/me", status_code=204)
def delete_me(s: Session, user: User):
    service.delete_user(s, user)
