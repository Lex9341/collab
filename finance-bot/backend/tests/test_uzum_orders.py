"""Импорт покупок со скриншотов Uzum. Все товары и заказы здесь выдуманные."""

import asyncio
import io
from datetime import date, datetime

import pytest
from aiogram import Bot, Dispatcher
from aiogram.types import CallbackQuery, Chat, Document, Message, Update, User
from test_api import auth, client  # noqa: F401
from test_bot import FakeTelegram

from app.api import routes
from app.bot import handlers, uzum_orders
from app.bot.handlers import make_router
from app.core import purchases, service
from app.core.ocr import Line, Photo
from app.core.orders import Item, NotOrders, Screen, _Text, parse
from app.core.purchases import Draft, Purchase
from app.core.receipt import parse_qr

OK = "Выдан покупателю"


def row(top, text, left=0.26):
    return _Text(text, left, top, top + 0.02)


def item_rows(top, name, count, cost, status=OK):
    lines = [row(top + i * 0.03, n) for i, n in enumerate(name)]
    y = top + len(name) * 0.03
    return [*lines, row(top, status, 0.75), row(y, "Цвет: Синий"), row(y + 0.03, "Размер: XL"),
            row(y + 0.06, f"Количество: {count}"), row(y + 0.1, f"Стоимость: {cost} сум"),
            row(y + 0.18, "ОСТАВИТЬ ОТЗЫВ", 0.72)]


def screen_rows(*parts):
    return sorted([row(0.13, "Мои заказы", 0.41), *(r for p in parts for r in p)], key=lambda r: r.top)


def test_parse_screen():
    found = parse(screen_rows(
        item_rows(0.4, ["Футболка мужская,", "размеры:", "48-52"], 2, "45 000"),
        item_rows(0.9, ["Кружка"], 1, "1 179 000", "Отменён"),
        [row(1.3, "Набор ручек"), row(1.3, OK, 0.75)]))  # низ экрана: цены не видно
    assert [(i.name, i.price_tiyin, i.quantity, i.delivered, i.day) for i in found.items] == [
        ("Футболка мужская, размеры: 48-52", 4500000, 2, True, None),
        ("Кружка", 117900000, 1, False, None)]
    assert found.items[0].details == "Цвет: Синий, Размер: XL" and found.cut == 1
    assert found.items[0].total_tiyin is None and found.items[1].total_tiyin == 117900000


def test_parse_order_header_and_other_screens():
    head = [row(0.3, "Заказ №100000001-0001", 0.06), row(0.34, "9 мая 2026, 10:18", 0.06)]
    item = parse(screen_rows(head, item_rows(0.5, ["Лампа"], 1, "50 000"))).items[0]
    assert item.day == date(2026, 5, 9) and item.order == "100000001-0001"
    closed = parse(screen_rows(head, [row(0.8, "1 товар · К оплате: 50 000 сум", 0.06)]))
    assert closed.items == [] and closed.hidden == ["100000001-0001"]
    with pytest.raises(NotOrders, match="страница товара"):
        parse([row(0.8, "49 500 сум с картой Uzum"), row(0.9, "55 000 без карты")])
    with pytest.raises(NotOrders):
        parse([row(0.1, "Korzinka"), row(0.2, "JAMI 5 000")])


def bought(name="Лампа", price=5000000, quantity=1, status=OK, **kw):
    return Item(name, price, quantity, status=status, **kw)


def test_draft_asks_and_never_guesses(s, user):
    draft = Draft()
    draft.add(Screen([bought(), bought("Чехол", 1000000, 3), bought("Мышь", 700000, status="В пути")]))
    draft.add(Screen([bought()]))  # скриншоты перекрылись
    draft.refresh(s, user)
    assert draft.repeated == 1 and len(draft.entries) == 3
    assert draft.question() == ("status", 2)
    draft.set_status("В пути", False)
    assert draft.question() == ("each", 1)
    # чек даёт и дату, и ответ, что цена за штуку
    qr = parse_qr("https://ofd.soliq.uz/check?t=UZ1&r=1&c=20261212120000&s=1")
    assert draft.use_receipt([3000000], date(2026, 12, 12), qr) == 1
    assert draft.entries[1].item.each is True and draft.question() == ("day", 0)
    draft.set_day(date(2026, 12, 1))
    assert draft.question() is None and draft.total_tiyin == 8000000
    assert [p.day.day for p in draft.purchases()] == [1, 12]


def test_saved_purchase_counts_and_is_not_added_twice(s, user):
    qr = parse_qr("https://ofd.soliq.uz/check?t=UZ1&r=1&c=20261212120000&s=1")
    day = date(2026, 12, 12)
    tx = purchases.save(s, user, [Purchase("Шапка (Цвет: Синий, Размер: 56)", 4500000, 1, day)], qr)[0]
    assert (tx.source, tx.category, tx.merchant) == ("uzum_market", "clothes", "Шапка")
    assert service.month_report(s, user, 2026, 12)["total_tiyin"] == 4500000
    assert "Uzum Market" in service.export_csv(s, user).decode("utf-8-sig")
    find = purchases.find_saved
    assert find(s, user, "Шапка (Цвет: Синий, Размер: 56)", 4500000, 1, None)
    assert not find(s, user, "Шапка (Цвет: Синий, Размер: 60)", 4500000, 1, None)
    assert not find(s, user, "Шапка (Цвет: Синий, Размер: 56)", 4500000, 2, None)
    assert not find(s, service.give_consent(s, 2), "Шапка (Цвет: Синий, Размер: 56)", 4500000, 1, None)
    assert service.find_receipt(s, user, qr) == tx  # этот же чек отдельно не добавить
    assert purchases.in_uzum(s, user, [4500000], date(2026, 12, 14)) == [tx]


def test_purchase_known_from_receipt_or_manual_entry(s, user):
    at = datetime(2026, 12, 12, 7)
    service.add_expense(s, user, "UZUM", 9000000, items=[("Lampa nastolnaya", 5000000, 1)], happened_at=at)
    service.add_expense(s, user, "лампа", 6000000, happened_at=at)
    find, day = purchases.find_saved, date(2026, 12, 13)
    assert find(s, user, "Lampa nastolnaya LED", 5000000, 1, day)
    assert find(s, user, "Лампа настольная", 6000000, 1, None)
    assert not find(s, user, "Чехол", 6000000, 1, None)


def test_api(client, monkeypatch):  # noqa: F811
    h = auth(1)
    client.post("/api/consent", headers=h)
    monkeypatch.setattr(routes, "read_orders", lambda data: Screen([bought(details="Цвет: Белый")]))
    assert client.post("/api/uzum/read", content=b"x").status_code == 401
    seen = client.post("/api/uzum/read", content=b"x", headers=h).json()["items"][0]
    assert seen["old"] is None and seen["day"] is None and seen["delivered"]
    row_ = {"name": "Лампа (Цвет: Белый)", "total_tiyin": 5000000, "quantity": 1, "day": "2026-12-01"}
    save = lambda **kw: client.post("/api/uzum/purchases", json={"items": [row_ | kw]}, headers=h)
    assert save(day=None).status_code == 422  # без даты не записываем
    assert save(day="2999-01-01").status_code == 400
    assert save().json() == {"saved": 1}
    assert client.post("/api/uzum/read", content=b"x", headers=h).json()["items"][0]["old"] == "2026-12-01"
    assert save().status_code == 428 and save(repeat_ok=True).status_code == 201


def test_bot_dialog(sessions, monkeypatch):
    asyncio.run(_dialog(sessions, monkeypatch))


async def _dialog(sessions, monkeypatch):
    telegram = FakeTelegram()
    bot = Bot("123456:TEST", session=telegram)
    dp = Dispatcher()
    dp.include_router(make_router(sessions))
    screens, receipt = [], []

    async def download(self, file):
        return io.BytesIO(b"x")

    monkeypatch.setattr(Bot, "download", download)
    monkeypatch.setattr(uzum_orders, "looks_like_screenshot", lambda data: bool(screens))
    monkeypatch.setattr(uzum_orders, "read_orders", lambda data: screens.pop(0))
    monkeypatch.setattr(handlers, "read_photo", lambda data: receipt[0])

    def message(who, **kw):
        return Message(message_id=5, date=datetime.now(), chat=Chat(id=who, type="private"),
                       from_user=User(id=who, is_bot=False, first_name="T"), **kw)

    async def feed(**kw):
        telegram.sent.clear()
        await dp.feed_update(bot, Update(update_id=1, **kw))
        return next(m for m in reversed(telegram.sent) if getattr(m, "text", None) or getattr(m, "reply_markup", None))

    async def picture(screen=None):
        if screen:
            screens.append(screen)
        file = Document(file_id="f", file_unique_id="u", mime_type="image/png")
        return await feed(message=message(1, document=file))

    async def send(text):
        return await feed(message=message(1, text=text))

    async def press(data, who=1):
        return await feed(callback_query=CallbackQuery(
            id="1", chat_instance="1", data=data, message=message(who, text="x"),
            from_user=User(id=who, is_bot=False, first_name="T")))

    def button(m, text):
        return next(b.callback_data for r in m.reply_markup.inline_keyboard for b in r if b.text == text)

    def names():
        with sessions() as s:
            me = service.get_user(s, 1)
            return sorted(t.merchant for t in service.month_transactions(s, me, 2026, 12))

    await press("consent")
    await press("consent", who=2)
    shot = Screen([bought(), bought("Мышь", 700000, 2, status="В пути")])
    seen = await picture(shot)
    assert "Статус «В пути»" in seen.text and "Лампа" in seen.text and names() == []
    assert "устарел" in (await press(button(seen, "Да, учесть"), who=2)).text
    seen = await press(button(seen, "Да, учесть"))
    assert "за штуку или за всё" in seen.text
    seen = await press(button(seen, "За всё"))
    assert "Когда вы это купили" in seen.text and "57 000 сум" in seen.text
    assert "Записал" in (await send("такси 20000")).text  # обычная трата не мешает
    assert "Не понял дату" in (await send("45.45.2026")).text
    seen = await send("12.12.2026")
    save = button(seen, "Сохранить")
    # Исправление суммы
    edit = await press(button(await press(button(seen, "Исправить")), "1. Лампа"))
    ask = await press(button(edit, "Сумма"))
    assert "Напишите сумму" in ask.text
    assert "60 000 сум" in (await send("60000")).text and "Мышь" not in names()
    assert "Записал покупки Uzum: 2 на 67 000 сум" in (await press(save)).text
    assert "Лампа" in names() and "Мышь" in names()
    assert "устарел" in (await press(save)).text  # второе нажатие ничего не добавит

    # Тот же экран ещё раз: мышь уже записана, лампа после исправления стоит иначе
    again = await picture(Screen([bought("Мышь", 700000, 2, status="В пути", each=False)]))
    assert "уже записано 12.12.2026" in again.text and "Записывать нечего" in again.text
    assert "ничего не записано" in (await press(button(again, "Отмена"))).text

    # Скриншот и чек вместе: дата из чека, вторая запись не появляется
    seen = await picture(Screen([bought("Чайник", 9900000)]))
    receipt.append(Photo(shop="UZUM", total_tiyin=9900000, items=[Line("Choynak", 9900000)],
                         happened_at=datetime(2026, 12, 10, 7),
                         qr=parse_qr("https://ofd.soliq.uz/check?t=UZ1&r=1&c=20261210120000&s=1")))
    seen = await picture()
    assert "10.12.2026" in seen.text
    await press(button(seen, "Сохранить"))
    assert names().count("Чайник") == 1
    assert "уже добавлен" in (await picture()).text
