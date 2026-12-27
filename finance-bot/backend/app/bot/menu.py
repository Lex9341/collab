import asyncio

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import MenuButtonWebApp, WebAppInfo
from sqlalchemy import select

from app.config import settings
from app.db.models import User


async def set_button(bot: Bot, telegram_id: int) -> None:
    if not settings.app_url:
        return
    button = MenuButtonWebApp(text="Расходы", web_app=WebAppInfo(url=settings.app_url))
    try:
        await bot.set_chat_menu_button(chat_id=telegram_id, menu_button=button)
    except (TelegramForbiddenError, TelegramBadRequest):
        pass  # человек заблокировал бота


async def set_all_buttons(bot: Bot, sessions, url: str) -> None:
    """Общую кнопку Telegram принимает, но не применяет, поэтому ставим каждому."""
    settings.app_url = url
    with sessions() as s:
        ids = list(s.scalars(select(User.telegram_id)))
    for telegram_id in ids:
        await set_button(bot, telegram_id)
        await asyncio.sleep(0.05)
