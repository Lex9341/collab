"""Скриншоты Payme и голос. Все имена и суммы здесь выдуманные."""

import asyncio
import io
from datetime import date, datetime

import pytest
from aiogram import Bot, Dispatcher
from aiogram.types import CallbackQuery, Chat, Document, Message, Update, User, Voice
from test_api import auth, client  # noqa: F401
from test_bot import FakeTelegram

from app.api import routes
from app.bot import handlers, payments
from app.bot.handlers import make_router
from app.core import payme, service
from app.core.entry import parse_entry
from app.core.orders import _Text
from app.core.payme import NotPayments, Payment, Payments, merge, parse
from app.core.speech import to_entry_text

TODAY = date(2026, 12, 30)
AT = datetime(2026, 12, 20, 14, 5)


def row(top, text, left=0.22):
    return _Text(text, left, top, top + 0.03)


def entry(top, name, kind, amount, clock):
    return [row(top, name), row(top, clock, 0.85), row(top + 0.05, kind), row(top + 0.13, amount)]


def history(*parts):
    return sorted([row(0.06, "21:17", 0.13), row(0.19, "История транзакций", 0.06),
                   row(0.55, "2 000 000 сум.", 0.17), *(r for p in parts for r in p)], key=lambda r: r.top)


def never(_):
    return False


def test_history():
    rows = history([row(0.66, "Вчера, 29 декабря", 0.06), row(0.66, "+16 000 сум.", 0.73)],
                   entry(0.77, "SAMPLE SHOP", "Магазин", "- 45 700 сум.", "11:25"),
                   entry(1.03, "Olim T.", "Перевод", "300 000 сум.", "9:07"),
                   [row(1.25, "5 января", 0.06)],
                   entry(1.35, "TAXI", "Транспорт", "-БО 300 сум.", "18:34"),
                   [row(1.77, "Q Найти транзакцию", 0.06), row(1.9, "19:50", 0.85)])
    found = parse(rows, TODAY, lambda r: r.text.startswith("300"))
    shop, transfer, taxi = found.items
    assert (shop.name, shop.amount_tiyin, shop.direction, shop.at) == (
        "SAMPLE SHOP", 4_570_000, "expense", datetime(2026, 12, 29, 11, 25))
    assert transfer.direction == "income" and "перевод" in transfer.ask and not shop.ask
    assert taxi.amount_tiyin == 0  # «-БО 300» это не 300
    assert taxi.at == datetime(2026, 1, 5, 18, 34) and taxi.category == "transport"
    assert found.cut == 1  # под строкой поиска виден край следующего платежа


def test_lost_minus_is_not_income():
    rows = history([row(0.66, "29 декабря", 0.06)], entry(0.77, "SHOP", "Магазин", "45 700 сум.", "11:25"))
    assert parse(rows, TODAY, never).items[0].direction is None
    assert parse(rows, TODAY, lambda r: True).items[0].direction == "income"


def test_opened_payment_and_receipts():
    opened = [row(0.23, "28 декабря, 18:34", 0.04), row(0.57, "Оплачено", 0.06), row(0.65, "BIR IKKI", 0.06),
              row(0.74, "TRADE MCHJ", 0.06), row(0.83, "-31 500 сум.", 0.06), row(1.29, "Квитанция", 0.12),
              row(1.6, "С карты", 0.06), row(1.9, "Отслеживать все траты", 0.06), row(2.06, "Здоровье", 0.06)]
    p = parse(opened, TODAY, never).items[0]
    assert (p.name, p.amount_tiyin, p.direction, p.kind) == ("BIR IKKI TRADE MCHJ", 3_150_000, "expense", "Здоровье")
    opened[1] = row(0.57, "Отменено", 0.06)
    assert "Отменено" in parse(opened, TODAY, never).items[0].ask
    receipt = [row(0.26, "Квитанция", 0.04), row(0.43, "BIR IKKI TRADE MCHJ", 0.17), row(0.69, "Время оплаты:", 0.04),
               row(0.69, "28.12.2026 18:34:07", 0.62), row(0.88, "Сумма платежа:", 0.04), row(0.88, "31 500.00 сум", 0.68)]
    q = parse(receipt, TODAY, never).items[0]
    assert payme.same_payment(p, q)
    transfer = [row(0.26, "Квитанция", 0.04), row(0.44, "Перевод между картами", 0.06),
                row(0.49, "29/12/2026, 16:41:20", 0.06), row(0.64, "Карта отправителя", 0.06),
                row(0.68, "**1234 - Olim T.", 0.06), row(0.76, "Карта получателя", 0.06), row(0.81, "**4321", 0.06),
                row(1.07, "Итого", 0.06), row(1.07, "20 000.00 сум", 0.71), row(1.62, "Статус", 0.06),
                row(1.62, "Перевод получен", 0.63), row(1.74, "Номер квитанции", 0.06)]
    t = parse(transfer, TODAY, never).items[0]
    assert (t.name, t.amount_tiyin, t.direction) == ("Olim T.", 2_000_000, "income")  # номера карты нет
    with pytest.raises(NotPayments):
        parse([row(0.1, "KORZINKA"), row(0.5, "JAMI 5 000 сум")], TODAY, never)


def test_merge_needs_two_equal_readings():
    def read(amount, minute=5, way="expense"):
        return Payments([Payment("SHOP", amount, way, AT.replace(minute=minute), top=0.7)])
    good = merge([read(100), read(100, 6), read(900)]).items
    assert len(good) == 1 and good[0].amount_tiyin == 100 and good[0].at == AT
    assert merge([read(100), read(900), read(500)]).items[0].amount_tiyin == 0
    assert merge([read(100), read(100, way="income")]).items[0].direction is None
    assert Payment("OMEGA МАХ", 1, None, None).name == "OMEGA MAX"
    assert Payment("Аптека MAX", 1, None, None).name == "Аптека MAX"


def test_saved_once_across_sources(s, user):
    p = Payment("SHOP", 100_000, "expense", AT, "Транспорт")
    tx = payme.save(s, user, [p])[0]
    assert (tx.source, tx.category, tx.happened_at) == ("payme", "transport", datetime(2026, 12, 20, 9, 5))
    assert payme.find_saved(s, user, p) == tx
    assert not payme.find_saved(s, user, Payment("SHOP", 100_000, "expense", AT.replace(hour=15)))
    assert not payme.find_saved(s, user, Payment("SHOP", 100_000, "income", AT))
    assert not payme.find_saved(s, service.give_consent(s, 2), p)
    # тот же платёж, записанный вручную или чеком
    assert service.find_repeat(s, user, "другое имя", 100_000, datetime(2026, 12, 20, 12)) == tx
    service.add_expense(s, user, "обед", 700_000, happened_at=datetime(2026, 12, 20, 7))
    assert payme.find_saved(s, user, Payment("CAFE", 700_000, "expense", AT))


@pytest.mark.parametrize("speech, name, sums, way", [
    ("такси двадцать тысяч", "такси", 20_000, "expense"),
    ("аптека семьдесят две тысячи пятьсот", "аптека", 72_500, "expense"),
    ("стипендия миллион двести тысяч", "стипендия", 1_200_000, "income"),
    ("зарплата три миллиона", "зарплата", 3_000_000, "income"),
    ("купил ботинки за триста пятьдесят тысяч", "ботинки", 350_000, "expense"),
    ("потратила двадцать тысяч на такси", "такси", 20_000, "expense"),
    ("интернет сто двадцать тысяч сун", "интернет", 120_000, "expense"),
    ("аренда полтора миллиона", "аренда", 1_500_000, "expense"),
    ("аренда полмиллиона", "аренда", 500_000, "expense"),
    ("обед пять сорок пять тысяч", "обед пять", 45_000, "expense"),  # не 50 тысяч
    ("чай тысяча сум", "чай", 1_000, "expense"),
    ("школа одиннадцать тысяч", "школа", 11_000, "expense"),
])
def test_spoken_numbers(speech, name, sums, way):
    e = parse_entry(to_entry_text(speech), "Asia/Tashkent")
    assert (e.merchant, e.amount_tiyin, e.direction) == (name, sums * 100, way)


def test_api(client, monkeypatch):  # noqa: F811
    h = auth(1)
    client.post("/api/consent", headers=h)
    monkeypatch.setattr(routes.payme, "read_payments", lambda data, today: Payments([
        Payment("Olim T.", 100_000, "income", AT, "Перевод")]))
    assert client.post("/api/payme/read", content=b"x").status_code == 401
    p = client.post("/api/payme/read", content=b"x", headers=h).json()["items"][0]
    assert p["at"] == "2026-12-20T14:05:00" and p["ask"] and p["old"] is None
    body = {k: p[k] for k in ("name", "amount_tiyin", "direction", "at", "timed", "kind")}
    save = lambda **kw: client.post("/api/payme/payments", json={"items": [body | kw]}, headers=h)
    assert save(direction=None).status_code == 422 and save(at="2999-01-01T10:00:00").status_code == 400
    assert save().json() == {"saved": 1}
    assert client.post("/api/payme/read", content=b"x", headers=h).json()["items"][0]["old"] == "2026-12-20"
    assert save().status_code == 428 and save(repeat_ok=True).status_code == 201


def test_bot(sessions, monkeypatch):
    asyncio.run(_bot(sessions, monkeypatch))


async def _bot(sessions, monkeypatch):
    telegram = FakeTelegram()
    bot = Bot("123456:TEST", session=telegram)
    dp = Dispatcher()
    dp.include_router(make_router(sessions))
    screens, heard = [], []

    async def download(self, file):
        return io.BytesIO(b"x")

    async def not_uzum(self, *args):
        return False

    monkeypatch.setattr(Bot, "download", download)
    monkeypatch.setattr(handlers.UzumOrders, "take", not_uzum)
    monkeypatch.setattr(handlers, "looks_like_screenshot", lambda data: True)
    monkeypatch.setattr(payments, "read_payments", lambda data, today: screens.pop(0))
    monkeypatch.setattr(handlers, "recognize", lambda data: heard.pop(0))

    def message(who=1, **kw):
        return Message(message_id=5, date=datetime.now(), chat=Chat(id=who, type="private"),
                       from_user=User(id=who, is_bot=False, first_name="T"), **kw)

    async def feed(**kw):
        telegram.sent.clear()
        await dp.feed_update(bot, Update(update_id=1, **kw))
        return next(m for m in reversed(telegram.sent) if getattr(m, "text", None) or getattr(m, "reply_markup", None))

    async def press(data, who=1):
        return await feed(callback_query=CallbackQuery(
            id="1", chat_instance="1", data=data, message=message(who, text="x"),
            from_user=User(id=who, is_bot=False, first_name="T")))

    async def picture(*items):
        screens.append(Payments(list(items)))
        return await feed(message=message(document=Document(file_id="f", file_unique_id="u", mime_type="image/png")))

    async def say(text):
        heard.append(text)
        return await feed(message=message(voice=Voice(file_id="v", file_unique_id="u", duration=3)))

    def button(m, text):
        return next(b.callback_data for r in m.reply_markup.inline_keyboard for b in r if b.text == text)

    def saved():
        with sessions() as s:
            me = service.get_user(s, 1)
            return sorted((t.merchant, t.amount_tiyin // 100, t.direction)
                          for t in service.month_transactions(s, me, 2026, 12))

    await press("consent")
    await press("consent", who=2)
    seen = await picture(Payment("SHOP", 0, "expense", AT), Payment("Olim T.", 30_000_000, "income", AT, "Перевод"),
                         Payment("KIOSK", 500_000, None, None), Payment("Sardor A.", 100_000, "expense", AT, "Перевод"))
    assert "Не прочитал сумму" in seen.text and saved() == []
    assert "устарел" in (await press(button(seen, "Не учитывать"), who=2)).text
    seen = await feed(message=message(text="45 тыс"))
    assert "Записать как доход" in seen.text
    seen = await press(button(seen, "Да, доход"))
    assert "Это доход или расход" in seen.text
    seen = await press(button(seen, "Расход"))
    assert "Какого числа" in seen.text
    assert "Записал" in (await feed(message=message(text="такси 20000"))).text  # трата не мешает
    seen = await feed(message=message(text="19.12.2026"))
    seen = await press(button(seen, "Не учитывать"))
    assert "Расходы: 50 000 сум" in seen.text and "Доходы: 300 000 сум" in seen.text
    done = await press(button(seen, "Сохранить"))
    assert "Записал платежи Payme: 3" in done.text
    assert {("SHOP", 45_000, "expense"), ("Olim T.", 300_000, "income"), ("KIOSK", 5_000, "expense")} <= set(saved())
    assert "Sardor A." not in str(saved())
    again = await picture(Payment("SHOP", 4_500_000, "expense", AT))
    assert "уже записано" in again.text and "Записывать нечего" in again.text
    await press(button(again, "Отмена"))

    before = saved()
    seen = await say("вчера обед сорок пять тысяч")
    assert "обед, 45 000 сум" in seen.text and saved() == before
    assert "Не записал" in (await press(button(seen, "Нет"))).text and saved() == before
    seen = await say("обед сорок пять тысяч")
    assert "Записал" in (await press(button(seen, "Записать"))).text
    assert "устарел" in (await press(button(seen, "Записать"))).text  # второе нажатие
    assert "Не понял сумму" in (await say("такси двадцать")).text
    assert "Не расслышал" in (await say("")).text
    assert "несколько сумм" in (await say("такси двадцать тысяч обед сорок тысяч")).text
