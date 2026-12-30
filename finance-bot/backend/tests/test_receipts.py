"""Чек от фото до истории. Все магазины, товары и суммы здесь выдуманные."""

import asyncio
import io
import os
import re
import sqlite3
from datetime import datetime, timedelta

import pytest
from aiogram import Bot, Dispatcher
from aiogram.types import CallbackQuery, Chat, Message, PhotoSize, Update, User
from test_api import auth, client  # noqa: F401
from test_bot import FakeTelegram

from app import backup
from app.api import routes
from app.bot import handlers
from app.bot.handlers import make_router
from app.config import settings
from app.core import photos, receipts, service
from app.core.ocr import Line, Photo, find_payment, parse_text
from app.core.receipt import parse_qr
from app.core.receipts import Card, Item
from app.db.models import Receipt, ReceiptDraft, ReceiptItem, Transaction, utcnow

AT = datetime(2026, 12, 10, 13, 40)  # 18:40 в Ташкенте


def shot(**kw) -> Photo:
    return Photo(**{"shop": "Lavka Test", "total_tiyin": 5450000, "happened_at": AT, "payment": "card",
                    "items": [Line("Non oq", 450000), Line("Sut 1L", 2000000, 2),
                              Line("Olma, kg", 3000000, 1.25, 125000)]} | kw)


class Dialog:
    """Бот с поддельным Telegram. Новый Dialog на той же базе — это перезапуск бота."""

    def __init__(self, sessions, monkeypatch, tmp=None):
        self.data, self.photo = b"\xff\xd8\xff one", None
        self.telegram = FakeTelegram()
        self.bot = Bot("123456:TEST", session=self.telegram)
        self.dp = Dispatcher()
        self.dp.include_router(make_router(sessions))

        async def download(bot, file):
            return io.BytesIO(self.data)

        async def no(*args, **kwargs):
            return False
        monkeypatch.setattr(Bot, "download", download)
        monkeypatch.setattr(handlers, "read_photo", lambda data: self.photo)
        monkeypatch.setattr(handlers, "looks_like_screenshot", lambda data: False)
        monkeypatch.setattr(handlers.UzumOrders, "take", no)

    def _message(self, who, **kw):
        return Message(message_id=5, date=datetime.now(), chat=Chat(id=who, type="private"),
                       from_user=User(id=who, is_bot=False, first_name="T"), **kw)

    def _feed(self, **kw):
        self.telegram.sent.clear()
        asyncio.run(self.dp.feed_update(self.bot, Update(update_id=1, **kw)))
        return self.telegram.sent[-1] if self.telegram.sent else None

    def say(self, text, who=1):
        return self._feed(message=self._message(who, text=text))

    def send(self, photo, data=None, who=1):
        self.photo, self.data = photo, data or self.data
        return self._feed(message=self._message(
            who, photo=[PhotoSize(file_id="f", file_unique_id="u", width=9, height=9)]))

    def press(self, data, who=1):
        return self._feed(callback_query=CallbackQuery(
            id="1", chat_instance="1", data=data, message=self._message(who, text="x"),
            from_user=User(id=who, is_bot=False, first_name="T")))


def button(sent, title):
    return next(b.callback_data for row in sent.reply_markup.inline_keyboard for b in row if title in b.text)


@pytest.fixture
def chat(sessions, user, monkeypatch):
    return Dialog(sessions, monkeypatch)


def test_everything_is_saved_and_survives_restart(sessions, s, user, chat, monkeypatch):
    service.add_expense(s, user, "такси", 1000000, happened_at=AT - timedelta(days=2))
    seen = chat.send(shot())
    for part in ("Lavka Test", "10.12.2026 18:40", "1. Non oq: 4 500 сум", "2 × 10 000 сум = 20 000 сум",
                 "1,25 × 25 000 сум = 30 000 сум, скидка 1 250 сум", "Скидка: 1 250 сум", "Итог: 54 500 сум",
                 "Оплата: Карта", "Категория: Еда", "сошлась"):
        assert part in seen.text
    assert [b.text for row in seen.reply_markup.inline_keyboard for b in row] == ["Сохранить", "Исправить", "Отмена"]
    assert s.query(Receipt).count() == 0  # до кнопки ничего не записано
    save = button(seen, "Сохранить")
    chat = Dialog(sessions, monkeypatch)  # бота перезапустили, а черновик на месте
    done = chat.press(save)
    assert done.text.startswith("✅ Сохранено\nСумма чека: 54 500 сум\nПотрачено за декабрь 2026: 64 500 сум")
    assert "уже обработан" in chat.press(save).text  # второе нажатие
    tx, receipt = s.query(Transaction).order_by(Transaction.id.desc()).first(), s.query(Receipt).one()
    assert (tx.merchant, tx.amount_tiyin, tx.happened_at, tx.category, tx.source) == (
        "Lavka Test", 5450000, AT, "food", "receipt_photo")
    assert (receipt.discount_tiyin, receipt.payment, receipt.timed) == (125000, "card", True)
    assert photos.path(receipt.photo).read_bytes() == b"\xff\xd8\xff one"
    assert os.stat(photos.path(receipt.photo)).st_mode & 0o077 == 0  # файл виден только хозяину компьютера
    assert [(i.name, i.total_tiyin, i.quantity, i.discount_tiyin) for i in s.query(ReceiptItem)] == [
        ("Non oq", 450000, 1, 0), ("Sut 1L", 2000000, 2, 0), ("Olma, kg", 3000000, 1.25, 125000)]


def test_same_receipt_is_not_saved_twice(s, user, chat):
    chat.press(button(chat.send(shot()), "Сохранить"))
    assert "уже сохранён" in chat.send(shot(total_tiyin=999900)).text  # тот же файл
    again = chat.send(shot(shop="LAVKA"), b"\xff\xd8\xff two")  # другое фото, сумма и минута те же
    assert "уже сохранён" in again.text and "Открыть чек" in again.reply_markup.inline_keyboard[0][0].text
    other = chat.send(shot(happened_at=AT + timedelta(hours=2)), b"\xff\xd8\xff three")
    ask = chat.press(button(other, "Сохранить"))
    assert "Похожая запись уже есть" in ask.text and s.query(Transaction).count() == 1
    assert "✅" in chat.press(button(ask, "Да, сохранить")).text  # две одинаковые покупки за день бывают
    link = "https://ofd.soliq.uz/check?t=UZ1&r=7&c=20261211184000&s={}"
    qr = [parse_qr(link.format(n)) for n in (1, 2)]
    first = shot(qr=qr[0], happened_at=qr[0].happened_at, total_tiyin=450000, items=[Line("Non", 450000)])
    chat.press(button(chat.send(first, b"4"), "Сохранить"))
    first.qr, first.total_tiyin = qr[1], 460000
    assert "уже сохранён" in chat.send(first, b"5").text  # номер тот же
    assert s.query(ReceiptDraft).count() == 0


def test_what_is_not_seen_is_asked(s, user, chat):
    seen = chat.send(Photo(shop="", total_tiyin=700000, items=[Line("Non", 450000), Line("Tuz", 0, doubt="price")]))
    save = button(seen, "Сохранить")
    assert "Не вижу названия магазина" in seen.text
    alert = chat.press(save)
    assert alert.show_alert and "магазина" in alert.text and s.query(Transaction).count() == 0
    assert "Не вижу дату" in chat.say("Lavka").text
    assert "Не понял дату" in chat.say("31.02.2026").text
    seen = chat.say("10.12.2026 18:40")
    assert "«Tuz»: не вижу цену" in seen.text and "Да, 2 500 сум" in seen.reply_markup.inline_keyboard[0][0].text
    assert "0 сум" not in seen.text.split("\n")[5]  # неизвестная цена не показана нулём
    seen = chat.press(button(seen, "Да, 2 500"))
    assert "способ оплаты" in seen.text
    seen = chat.press(button(seen, "Наличные"))
    assert "✅ Сохранено" in chat.press(button(seen, "Сохранить")).text
    tx = s.query(Transaction).one()
    assert (tx.merchant, tx.happened_at, s.query(Receipt).one().payment) == ("Lavka", AT, "cash")


def test_unknown_is_saved_as_unknown(s, user, chat):
    seen = chat.send(Photo(shop="Lavka", total_tiyin=700000, happened_at=AT, timed=False,
                           items=[Line("Non", 450000), Line("Tuz", 0, doubt="price")]))
    seen = chat.press(button(seen, "Не знаю цену"))
    ask = chat.press(button(chat.press(button(seen, "Не знаю")), "Сохранить"))
    for part in ("цена не указана", "Способ оплаты не указан", "Время покупки не видно", "Разница 2 500 сум"):
        assert part in ask.text
    chat.press(button(ask, "Да, сохранить"))
    item = s.query(ReceiptItem).order_by(ReceiptItem.id.desc()).first()
    assert (item.name, item.total_tiyin, s.query(Receipt).one().payment) == ("Tuz", 0, "")
    opened = chat.press(f"h:o:{s.query(Transaction).one().id}")
    assert "Tuz: цена не указана" in opened.text and "Оплата: не указана" in opened.text


def test_difference_and_doubts_need_an_answer(s, user, chat):
    wrong = shot(total_tiyin=6000000, items=[*shot().items[:2], Line("Olma, kg", 3000000, 1, 0, "quantity")])
    seen = chat.send(wrong)
    assert "Не сходится: товаров на 54 500 сум, итог 60 000 сум. Разница 5 500 сум" in seen.text
    assert "3. ❓ Olma" in seen.text
    ask = chat.press(button(seen, "Сохранить"))
    assert "Разница 5 500 сум" in ask.text and "не разобрал количество" in ask.text
    assert s.query(Transaction).count() == 0
    old = button(ask, "Да, сохранить")
    draft = s.query(ReceiptDraft).one().id
    chat.press(f"q:{draft}:set:total")
    assert "сошлась" in chat.say("54500").text
    assert "Перед записью" in chat.press(old).text  # старое «да» было про другой чек
    chat.press(f"q:{draft}:set:count:2")
    assert "сум" in chat.say("1,25").text
    assert "✅ Сохранено" in chat.press(f"q:{draft}:save").text
    assert s.query(ReceiptItem).order_by(ReceiptItem.id.desc()).first().quantity == 1.25


@pytest.mark.parametrize("discount,items,total,gap", [
    (0, [(100, 0), (200, 0)], 300, 0),
    (50, [(100, 0), (200, 0)], 250, 0),  # скидка только внизу чека
    (50, [(100, 0), (150, 50)], 250, 0),  # скидка уже в цене
    (50, [(100, 0), (200, 0)], 300, 0),  # внизу просто напомнили о скидке
    (50, [(100, 0), (150, 50)], 260, -10),
    (50, [(100, 0), (200, 0)], 260, -10),
    (0, [(100, 0), (200, 0)], 290, 10),
])
def test_difference(discount, items, total, gap):
    card = Card(total_tiyin=total, discount_tiyin=discount, items=[Item("x", a, 1, d) for a, d in items])
    assert receipts.difference(card) == gap


def test_ordinary_expense_is_not_an_answer(s, user, chat):
    chat.send(shot(shop="", total_tiyin=None))
    assert "Записал" in chat.say("такси 25000").text
    draft = s.query(ReceiptDraft).one()
    draft.data = draft.data | {"asked_at": 0}  # вопрос задали давно
    s.commit()
    assert "Записал" in chat.say("7000").text


def test_history_search_edit_and_delete(s, user, chat):
    chat.press(button(chat.send(shot()), "Сохранить"))
    second = shot(shop="Дорихона", total_tiyin=900000, happened_at=datetime(2026, 11, 3, 6), items=[
        Line("Витамин С", 900000)])
    done = chat.press(button(chat.send(second, b"2"), "Сохранить"))
    assert "Потрачено за ноябрь 2026: 9 000 сум" in done.text
    assert "Чеки: 2" in chat.say("/history").text
    for query, shop in (("lavka", "Lavka"), ("витамин", "Дорихона"), ("olmo", "Lavka"), ("10.12.2026", "Lavka"),
                        ("ноябрь 2026", "Дорихона"), ("11.2026", "Дорихона")):
        found = chat.say(f"/history {query}").text
        assert ": 1</b>" in found and shop in found, query
    assert "Ничего не нашлось" in chat.say("/history хлеб").text
    tx = s.query(Transaction).filter_by(merchant="Lavka Test").one()
    assert "Ничего" in chat.press(button(chat.press(f"h:e:{tx.id}"), "Отмена")).text
    chat.press(f"h:e:{tx.id}")
    draft = s.query(ReceiptDraft).one().id
    chat.press(f"q:{draft}:set:price:0")
    chat.say("4600")
    chat.press(f"q:{draft}:set:total")
    ask = chat.press(button(chat.say("54600"), "Сохранить"))
    assert "Итог: 54 500 сум → 54 600 сум" in ask.text and "Non oq, 4 500 сум → Non oq, 4 600 сум" in ask.text
    s.expire_all()
    assert s.get(Transaction, tx.id).amount_tiyin == 5450000  # без «Да» ничего не меняем
    assert "✅ Изменено\nСумма чека: 54 600 сум" in chat.press(button(ask, "Да, изменить")).text
    s.expire_all()
    receipt = s.query(Receipt).filter_by(transaction_id=tx.id).one()
    assert (tx.amount_tiyin, receipt.payment, receipt.discount_tiyin) == (5460000, "card", 125000)
    file = photos.path(receipt.photo)
    assert "Удалить эту запись?" in chat.press(f"x:{tx.id}").text and file.exists()
    chat.press(f"y:{tx.id}")
    assert not file.exists() and s.query(Receipt).count() == 1


def test_strangers_see_nothing(sessions, s, user, chat):
    seen = chat.send(shot())
    service.give_consent(s, 2)
    save = button(seen, "Сохранить")
    assert "уже обработан" in chat.press(save, who=2).text
    chat.press(save)
    tx = s.query(Transaction).one()
    for data in (f"h:o:{tx.id}", f"h:f:{tx.id}", f"h:e:{tx.id}"):
        assert "нет" in chat.press(data, who=2).text
    assert "Чеки: 0" in chat.say("/history", who=2).text
    file = photos.path(s.query(Receipt).one().photo)
    chat.press("del:yes", who=2)
    assert file.exists()
    chat.press("del:yes")
    assert not file.exists()


def test_photo_can_be_added_to_an_old_receipt(s, user, chat):
    old = service.add_expense(s, user, "Lavka Test", 5450000, items=[("Non", 5450000, 1)], happened_at=AT,
                              receipt={"timed": True})
    ask = chat.send(shot())
    assert "Добавить это фото?" in ask.text
    chat.press(button(ask, "Добавить фото"))
    receipt = s.query(Receipt).one()
    assert (receipt.payment, receipt.discount_tiyin) == ("card", 125000) and photos.path(receipt.photo)
    assert s.query(ReceiptItem).one().total_tiyin == 5450000 and old.amount_tiyin == 5450000


def test_api_flow(client, monkeypatch, sessions):  # noqa: F811
    h = auth(71)  # свой номер: лимит «12 фото в минуту» общий на все тесты
    client.post("/api/consent", headers=h)
    monkeypatch.setattr(routes, "read_photo", lambda data: shot(
        items=[*shot().items[:2], Line("Olma, kg", 2900000, 1.25, 125000, "price")]))
    seen = client.post("/api/receipts/photo", content=b"\xff\xd8\xff a", headers=h).json()
    assert client.get("/api/receipts", headers=h).json()["drafts"][0]["draft"] == seen["draft"]
    body = {k: seen[k] for k in ("shop", "total_tiyin", "discount_tiyin", "payment", "happened_at", "timed",
                                 "items", "doubts", "qr", "draft")}
    ask = client.post("/api/receipts", json=body, headers=h)
    assert ask.status_code == 428 and "Разница 1 000 сум" in ask.json()["detail"]
    saved = client.post("/api/receipts", json=body | {"accept": True}, headers=h)
    assert saved.status_code == 201 and "Потрачено за декабрь 2026: 54 500 сум" in saved.json()["text"]
    assert client.post("/api/receipts", json=body | {"accept": True}, headers=h).status_code == 410
    assert client.post("/api/receipts", json=body | {"accept": True, "draft": None}, headers=h).status_code == 409
    assert client.post("/api/receipts/photo", content=b"\xff\xd8\xff a", headers=h).status_code == 409
    one = f"/api/receipts/{saved.json()['id']}"
    full = client.get(one, headers=h).json()
    assert full["photo"] == "image/jpeg" and full["discount_tiyin"] == 125000 and len(full["items"]) == 3
    photo = client.get(one + "/photo", headers=h)
    assert photo.content == b"\xff\xd8\xff a" and "no-store" in photo.headers["cache-control"]
    stranger = auth(72)
    client.post("/api/consent", headers=stranger)
    for path in (one, one + "/photo"):
        assert client.get(path, headers=stranger).status_code == 404
        assert client.get(path).status_code == 401
    assert client.put(one, json=body, headers=stranger).status_code == 404
    edit = {k: full[k] for k in body if k in full} | {"payment": "cash"}
    ask = client.put(one, json=edit, headers=h)
    assert ask.status_code == 428 and "Оплата: Карта → Наличные" in ask.json()["detail"]
    assert client.get(one, headers=h).json()["payment"] == "card"
    assert client.put(one, json=edit | {"accept": True}, headers=h).status_code == 200
    assert client.get(one, headers=h).json()["payment"] == "cash"
    found = client.get("/api/receipts?q=olma", headers=h).json()["items"]
    assert found[0]["hits"][0]["name"] == "Olma, kg"
    assert client.get("/api/receipts?day=2026-12-10", headers=h).json()["items"]
    assert not client.get("/api/receipts?day=2026-12-11", headers=h).json()["items"]
    seen = client.post("/api/receipts/photo", content=b"\xff\xd8\xff b", headers=h)
    assert seen.status_code == 409  # сумма и минута те же, фото другое
    assert seen.json()["detail"]["draft"] is None  # своё фото у чека уже есть
    with sessions() as s:
        file = photos.path(s.query(Receipt).one().photo)
    assert client.delete(f"/api/transactions/{saved.json()['id']}", headers=h).status_code == 204
    assert not file.exists()
    draft = client.post("/api/receipts/photo", content=b"\xff\xd8\xff b", headers=h).json()["draft"]
    client.delete(f"/api/receipts/drafts/{draft}", headers=stranger)
    assert client.get("/api/receipts", headers=h).json()["drafts"]
    client.delete(f"/api/receipts/drafts/{draft}", headers=h)
    assert not client.get("/api/receipts", headers=h).json()["drafts"]


def test_photo_for_a_receipt_saved_without_one(client, monkeypatch):  # noqa: F811
    h, stranger = auth(73), auth(74)
    client.post("/api/consent", headers=h)
    client.post("/api/consent", headers=stranger)
    monkeypatch.setattr(routes, "read_photo", lambda data: shot())
    seen = client.post("/api/receipts/photo", content=b"\xff\xd8\xff a", headers=h).json()
    body = {k: seen[k] for k in ("shop", "total_tiyin", "discount_tiyin", "payment", "happened_at", "timed",
                                 "items", "doubts", "qr")}
    client.delete(f"/api/receipts/drafts/{seen['draft']}", headers=h)
    tx = client.post("/api/receipts", json=body | {"accept": True}, headers=h).json()["id"]
    one = f"/api/receipts/{tx}"
    before = client.get(one, headers=h).json()
    assert client.get(one + "/photo", headers=h).status_code == 404

    def send():
        return client.post("/api/receipts/photo", content=b"\xff\xd8\xff a", headers=h)

    again = send()
    same = again.json()["detail"]
    assert again.status_code == 409 and same["id"] == tx and "уже сохранён" in same["text"]
    draft = {"draft": same["draft"]}
    assert client.post(one + "/photo", json=draft, headers=stranger).status_code == 404
    assert client.post(one + "/photo", json=draft, headers=h).status_code == 204
    assert client.post(one + "/photo", json=draft, headers=h).status_code == 410  # второе нажатие
    assert client.get(one + "/photo", headers=h).content == b"\xff\xd8\xff a"
    after = client.get(one, headers=h).json()
    assert {**after, "photo": None} == {**before, "photo": None}
    assert len(client.get("/api/receipts", headers=h).json()["items"]) == 1
    assert not client.get("/api/receipts", headers=h).json()["drafts"]
    assert send().json()["detail"]["draft"] is None


def test_daily_copy(tmp_path, monkeypatch, user):
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{tmp_path}/live.db")
    monkeypatch.setattr(settings, "copies_keep", 3)
    with sqlite3.connect(tmp_path / "live.db") as db:
        db.execute("create table t (x)")
        db.execute("insert into t values (42)")
    name = photos.put(1, b"\xff\xd8\xff photo")
    today = utcnow().date()
    made = [backup.make_copy(today + timedelta(days=i)) for i in range(5)]
    assert backup.make_copy(today + timedelta(days=4)) is None  # за день одна копия
    assert [p.name for p in backup.copies()] == [p.name for p in made[2:]]  # старые убраны
    assert (made[4] / "photos" / name).read_bytes() == b"\xff\xd8\xff photo"
    with sqlite3.connect(made[4] / "finance.db") as db:
        assert db.execute("select x from t").fetchone() == (42,)
    assert backup.last_copy() and os.stat(settings.copies_dir).st_mode & 0o077 == 0
    photos.remove(name)
    assert (made[4] / "photos" / name).exists()  # удалили чек по ошибке: в копии фото ещё есть


@pytest.mark.parametrize("name", ["../../.env", "1/../../x.jpg", "/etc/passwd", "1/abc.jpg", ""])
def test_photo_name_cannot_leave_the_folder(name):
    assert photos.path(name) is None


@pytest.mark.parametrize("line,way", [
    ("Наличные: 54 500,00", "cash"), ("Naqd pul 54 500.00", "cash"), ("Bank kartalari 54,500.00", "card"),
    ("Безналичные 54 500", "card"), ("UZCARD 54 500", "card"), ("Наличные: 0,00", ""),
    ("Бонусная карта 1234", ""), ("Картошка 5 000", ""), ("Дисконтная карта -5 000", ""),
])
def test_payment_method(line, way):
    assert find_payment([line]) == way


def test_text_with_discount_and_payment():
    photo = parse_text("LAVKA TEST\n10.12.2026 18:40\nХлеб белый\n2 x 5 000 = 10 000\nМасло\n"
                       "1 x 28 000 = 28 000\nСкидка: 3 000\nИТОГО: 35 000\nНаличные 0,00\nUzcard 35 000")
    assert (photo.discount_tiyin, photo.payment, photo.total_tiyin) == (300000, "card", 3500000)
    assert photo.timed and photo.matches and not re.search("Скидка", " ".join(i.name for i in photo.items))
