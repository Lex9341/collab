import asyncio
import io
from datetime import datetime

from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.types import CallbackQuery, Chat, Message, PhotoSize, Update, User

from app.bot import handlers
from app.bot.handlers import make_router
from app.bot.menu import set_all_buttons
from app.config import settings
from app.core.ocr import Line, Photo
from app.core.uzum import Product
from app.db.models import utcnow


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

    async def download(self, file):
        return io.BytesIO(b"x")

    monkeypatch.setattr(Bot, "download", download)
    monkeypatch.setattr(handlers, "read_photo", lambda data: Photo(
        shop="Makro", total_tiyin=400000, items=[Line("Non", 400000, 2)], payment="card",
        happened_at=utcnow()))

    async def fetch(url):
        return Product("Non oq", 150000, url)

    monkeypatch.setattr(handlers, "fetch_product", fetch)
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

    async def send_photo(who=1):
        telegram.sent.clear()
        picture = message(None, who).model_copy(update={
            "message_id": 50,
            "photo": [PhotoSize(file_id="f", file_unique_id="u", width=9, height=9)]})
        await dp.feed_update(bot, Update(update_id=1, message=picture))
        return telegram.sent[-1]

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
    link = "https://ofd.soliq.uz/check?t=UZ1&r=25000&c=20261227120000&s=1"
    assert "фото чека" in (await send(link)).text  # цифры ссылки не сумма
    assert "Зря" in (await press("v:1:waste")).text
    assert "Еда" in (await press("s:1:food")).text
    assert "25 000 сум" in (await send("/month")).text
    assert "до <b>25 000 сум" in (await send("/waste")).text
    assert "Еда" in (await send("/limit еда 500000")).text
    assert "Категории" in (await send("/limit кафе 500000")).text  # такой категории больше нет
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
    photo = await send_photo()
    assert "Non: 2 × 2 000 сум = 4 000 сум" in photo.text and "сошлась" in photo.text
    save = photo.reply_markup.inline_keyboard[0][0].callback_data
    assert "обработан" in (await press(save, who=2)).text  # чужой чек не записать
    saved = await press(save)
    assert "Сохранено" in saved.text and "92 000 сум" in saved.text
    uzum = saved.reply_markup.inline_keyboard[0][1].callback_data
    assert "устарел" in (await press("r:50")).text  # кнопка из старой версии
    assert "обработан" in (await press(save)).text  # второе нажатие не создаёт дубль
    assert "92 000 сум" in (await send("/month")).text
    link = "https://uzum.uz/uz/product/non-1?skuId=5"
    assert "Сначала" in (await send(link, who=2)).text  # без чека сравнивать не с чем
    compare = await press(uzum)
    assert "uzum.uz/ru/search?query=Non" in compare.reply_markup.inline_keyboard[0][0].url
    ask = await send(link)
    button = ask.reply_markup.inline_keyboard[0][0].callback_data
    assert "ещё раз" in (await press(button, who=2)).text  # чужой товар не видно
    assert "дешевле на 500 сум" in (await press(button)).text
    assert "дешевле на 500 сум" in (await press(uzum)).text
    assert "нет товаров" in (await press(uzum, who=2)).text
    await press("del:yes")
    assert "Telegram ID" in (await send("/month")).text
