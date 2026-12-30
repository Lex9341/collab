"""Доходы, даты, повторы, большие траты и переход на семь категорий."""

import asyncio
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from aiogram import Bot, Dispatcher
from aiogram.types import CallbackQuery, Chat, Message, Update, User
from alembic.config import Config
from conftest import sign
from test_api import auth, client  # noqa: F401
from test_bot import FakeTelegram

from alembic import command
from app.bot.handlers import make_router
from app.config import settings
from app.core import service
from app.core.entry import BadDate, parse_entry

NOW = datetime(2026, 12, 30, 1, 0, tzinfo=ZoneInfo("Asia/Tashkent"))


@pytest.mark.parametrize("text,name,sums,direction,day", [
    ("такси 20000", "такси", 20000, "expense", None),
    ("зарплата 3 млн", "зарплата", 3000000, "income", None),
    ("3 млн зарплата", "зарплата", 3000000, "income", None),
    ("получил стипендию 900000", "получил стипендию", 900000, "income", None),
    ("магазин премиум 50000", "магазин премиум", 50000, "expense", None),
    ("+500000 подработка", "подработка", 500000, "income", None),
    ("+ 500 000", "Доход", 500000, "income", None),
    ("вчера стипендия 900 000", "стипендия", 900000, "income", "2026-12-29"),
    ("вчера такси 20 тысяч", "такси", 20000, "expense", "2026-12-29"),
    ("сегодня обед 45000", "обед", 45000, "expense", None),
    ("25.12 обед 45000", "обед", 45000, "expense", "2026-12-25"),
    ("обед 45000 31.12", "обед", 45000, "expense", "2025-12-31"),  # будущей даты нет, значит прошлый год
    ("01.11.2026 обед 45000", "обед", 45000, "expense", "2026-11-01"),
    ("кофе 25.12", "кофе", 25.12, "expense", None),  # это цена, а не дата
    ("сыр 02.10 кг 45000", "сыр 02.10 кг", 45000, "expense", None),
    ("такси 25 000", "такси", 25000, "expense", None),
    ("аренда 3.500.000", "аренда", 3500000, "expense", None),
])
def test_entry(text, name, sums, direction, day):
    entry = parse_entry(text, "Asia/Tashkent", NOW)
    assert (entry.merchant, entry.amount_tiyin, entry.direction) == (name, round(sums * 100), direction)
    assert (entry.happened_at and f"{entry.happened_at:%Y-%m-%d %H}") == (day and day + " 07")


@pytest.mark.parametrize("text", ["31.02 обед 45000", "01.01.2027 обед 45000"])
def test_bad_date_is_not_guessed(text):
    with pytest.raises(BadDate):
        parse_entry(text, "Asia/Tashkent", NOW)


def test_income_does_not_touch_expenses_and_limits(s, user):
    service.set_limit(s, user, "total", 1000)
    income = service.add_expense(s, user, "зарплата", 5000, direction="income")
    assert service.limit_warnings(s, user, income) == []
    service.add_expense(s, user, "такси", 300)
    report = service.month_report(s, user, *service.current_month(user))
    assert (report["income_tiyin"], report["total_tiyin"]) == (5000, 300)
    assert report["limits"][0]["spent_tiyin"] == 300 and report["findings"] == []
    assert [c["code"] for c in report["categories"]] == ["transport"]
    assert "зарплата;Доход;50,00;;Доход" in service.export_csv(s, user).decode("utf-8-sig")


def test_repeat(s, user):
    at = datetime(2026, 12, 20, 7)
    service.add_expense(s, user, "Такси", 100, happened_at=at)
    find = service.find_repeat
    assert find(s, user, "такси", 100, at + timedelta(hours=3))
    assert not find(s, user, "такси", 100, at + timedelta(hours=20))  # другой день
    assert not find(s, user, "такси", 101, at)
    assert not find(s, user, "обед", 100, at)
    assert not find(s, user, "такси", 100, at, "income")
    # чек и запись вручную: названия разные, но это может быть одна покупка
    assert find(s, user, "Korzinka", 100, at + timedelta(hours=20), source="receipt_photo")
    assert not find(s, service.give_consent(s, 2), "такси", 100, at)


def test_flags(s, user):
    at = datetime(2026, 12, 20, 7)
    add = service.add_expense
    old = [add(s, user, "такси", 2_000_000, happened_at=at - timedelta(days=i)) for i in range(1, 5)]
    few = add(s, user, "такси", 20_000_000, happened_at=at)
    assert service.tx_flags(s, user, [few])[few.id] == []  # всего 4 траты: сравнивать не с чем
    last = add(s, user, "метро", 2_000_000, happened_at=at - timedelta(days=9))
    assert service.tx_flags(s, user, [few])[few.id] == ["big"]
    again = add(s, user, "такси", 2_000_000, happened_at=old[0].happened_at)
    flags = service.tx_flags(s, user, [*old, last, again])
    assert flags[again.id] == flags[old[0].id] == ["repeat"]
    assert flags[old[1].id] == flags[last.id] == []


def test_api_income_repeat_and_flags(client):  # noqa: F811
    h = auth(1)
    client.post("/api/consent", headers=h)
    body = {"merchant": "Зарплата", "amount_tiyin": 500, "direction": "income"}
    tx = client.post("/api/transactions", json=body, headers=h).json()
    assert (tx["direction"], tx["category"]) == ("income", "income")
    assert client.patch(f"/api/transactions/{tx['id']}", json={"category": "food"},
                        headers=h).status_code == 400
    assert client.post("/api/transactions", json=body | {"category": "food"},
                       headers=h).status_code == 400
    again = client.post("/api/transactions", json=body, headers=h)
    assert again.status_code == 428 and "Похожая запись" in again.json()["detail"]
    assert client.post("/api/transactions", json=body | {"repeat_ok": True},
                       headers=h).status_code == 201
    data = client.get("/api/month", headers=h).json()
    assert (data["income_tiyin"], data["total_tiyin"]) == (1000, 0)
    assert [t["flags"] for t in data["transactions"]] == [["repeat"], ["repeat"]]
    assert "income" not in data["all_categories"]
    assert sign(1)


def test_bot_income_repeat_and_confirmations(sessions):
    asyncio.run(_bot(sessions))


async def _bot(sessions):
    telegram = FakeTelegram()
    bot = Bot("123456:TEST", session=telegram)
    dp = Dispatcher()
    dp.include_router(make_router(sessions))

    def message(text, who):
        return Message(message_id=7, date=datetime.now(), chat=Chat(id=who, type="private"),
                       from_user=User(id=who, is_bot=False, first_name="T"), text=text)

    async def feed(**kw):
        telegram.sent.clear()
        await dp.feed_update(bot, Update(update_id=1, **kw))
        return telegram.sent[-1]

    async def send(text, who=1):
        return await feed(message=message(text, who))

    async def press(data, who=1):
        return await feed(callback_query=CallbackQuery(
            id="1", chat_instance="1", data=data, message=message("x", who),
            from_user=User(id=who, is_bot=False, first_name="T")))

    def count():
        with sessions() as s:
            return len(service.month_transactions(s, service.get_user(s, 1),
                                                  *service.current_month(service.get_user(s, 1))))

    await press("consent")
    await press("consent", who=2)
    assert "Записал доход" in (await send("зарплата 3 млн")).text
    assert "Записал\n" in (await send("такси 20 тысяч")).text
    ask = await send("такси 20000")
    yes, no = (b.callback_data for b in ask.reply_markup.inline_keyboard[0])
    assert "Похожая запись" in ask.text and count() == 2  # без ответа не записали
    assert "устарел" in (await press(yes, who=2)).text and count() == 2
    assert "Не записал" in (await press(no)).text and count() == 2
    await send("такси 20000")
    assert "Записал" in (await press(yes)).text and count() == 3
    assert "устарел" in (await press(yes)).text and count() == 3
    assert "Удалить эту запись?" in (await press("x:3")).text and count() == 3
    assert "20 000" in (await press("k:3")).text and count() == 3
    assert "Удалено" in (await press("y:3")).text and count() == 2
    assert "доход?" in (await press("f:2")).text
    with sessions() as s:
        assert service.get_tx(s, service.get_user(s, 1), 2).direction == "expense"
    assert "Доход" in (await press("g:2:income")).text
    assert "Транспорт" in (await press("g:2:expense")).text
    report = (await send("/month")).text
    assert "Доходы: 3 000 000 сум" in report and "20 000 сум" in report
    assert "не наступила" in (await send("обед 45000 01.01.2099")).text


def test_migration_moves_categories_and_keeps_money(tmp_path, monkeypatch):
    path = tmp_path / "t.db"
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{path}")
    config = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    config.set_main_option("script_location", str(Path(__file__).parents[1] / "alembic"))
    config.config_file_name = None  # не трогать настройки логов
    command.upgrade(config, "5b7d20c9e1aa")
    db = sqlite3.connect(path)
    db.execute("INSERT INTO users(id, telegram_id, timezone) VALUES (1, 1, 'Asia/Tashkent')")
    old = ["food", "cafe", "home", "health", "subs", "fee", "transport"]
    for i, c in enumerate(old, 1):
        db.execute("INSERT INTO transactions VALUES (?,1,'manual','expense',?,'UZS',"
                   "'2026-12-01','x',?,NULL,'2026-12-01')", (i, i * 100, c))
    db.executemany("INSERT INTO limits(user_id, category, amount_tiyin) VALUES (1,?,?)",
                   [("cafe", 10), ("food", 20), ("total", 99)])
    db.commit()
    command.upgrade(config, "head")
    assert [r[0] for r in db.execute("SELECT category FROM transactions ORDER BY id")] == [
        "food", "food", "comm", "other", "fun", "other", "transport"]
    assert db.execute("SELECT sum(amount_tiyin), count(*) FROM transactions").fetchone() == (2800, 7)
    assert sorted(db.execute("SELECT category, amount_tiyin FROM limits")) == [("food", 30), ("total", 99)]
