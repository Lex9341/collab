import asyncio
from datetime import datetime

from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from app.bot.handlers import make_router
from app.bot.menu import set_all_buttons
from app.config import settings


class FakeTelegram(BaseSession):
    def __init__(self):
        super().__init__()
        self.sent = []

    async def make_request(self, bot, method, timeout=None):
        self.sent.append(method)
        return True

    async def close(self): ...

    async def stream_content(self, *args, **kwargs):
        yield b""


def test_main_scenario(sessions, monkeypatch):
    monkeypatch.setattr(settings, "app_url", "https://old.example")
    asyncio.run(scenario(sessions))


async def scenario(sessions):
    telegram = FakeTelegram()
    bot = Bot("123456:TEST", session=telegram)
    dp = Dispatcher()
    dp.include_router(make_router(sessions))

    def message(text, who, kind="private"):
        return Message(message_id=1, date=datetime.now(), chat=Chat(id=who, type=kind),
                       from_user=User(id=who, is_bot=False, first_name="T"), text=text)

    async def send(text, who=1, kind="private"):
        telegram.sent.clear()
        await dp.feed_update(bot, Update(update_id=1, message=message(text, who, kind)))
        return telegram.sent[-1] if telegram.sent else None

    async def press(data, who=1):
        telegram.sent.clear()
        call = CallbackQuery(id="1", chat_instance="1", data=data, message=message("x", who),
                             from_user=User(id=who, is_bot=False, first_name="T"))
        await dp.feed_update(bot, Update(update_id=1, callback_query=call))
        return telegram.sent[-1]

    assert "Telegram ID" in (await send("такси 25000")).text  # без согласия не записываем
    assert "Готово" in (await press("consent")).text
    assert "трат пока нет" in (await send("/month")).text
    assert "25 000 сум" in (await send("такси <b> 25000")).text
    assert await send("такси 25000", kind="group") is None
    assert "Зря" in (await press("v:1:waste")).text
    assert "Кафе" in (await press("s:1:cafe")).text
    assert "25 000 сум" in (await send("/month")).text
    assert "до <b>25 000 сум" in (await send("/waste")).text
    assert "Кафе" in (await send("/limit кафе 500000")).text
    assert (await send("/export")).document.filename == "rashody.csv"
    await press("consent", who=2)
    buttons = [m for m in telegram.sent if type(m).__name__ == "SetChatMenuButton"]
    assert [b.chat_id for b in buttons] == [2]  # новичок сразу получает кнопку
    telegram.sent.clear()
    await set_all_buttons(bot, sessions, "https://new.example")
    assert [(b.chat_id, b.menu_button.web_app.url) for b in telegram.sent] == [
        (1, "https://new.example"), (2, "https://new.example")]
    assert "удалена" in (await press("x:1", who=2)).text  # чужую запись не видно
    assert "25 000 сум" in (await send("/month")).text
    assert "Сколько" in (await send("обед")).text  # сначала название, потом сумма
    assert "<b>обед</b>: 45 000 сум" in (await send("45 тыс")).text
    assert "Без названия" in (await send("1000")).text
    await send("хлеб 5000\nмолоко 12000")
    assert len(telegram.sent) == 2
    assert "несколько сумм" in (await send("такси 25000 обед 40000")).text
    assert "88 000 сум" in (await send("/month")).text
    await press("del:yes")
    assert "Telegram ID" in (await send("/month")).text
