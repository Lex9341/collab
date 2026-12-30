import asyncio
import logging
from contextlib import asynccontextmanager, suppress

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramNetworkError
from aiogram.types import BotCommand
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.api.routes import router as api_router
from app.backup import keep_copies
from app.bot.handlers import COMMANDS, make_router
from app.bot.menu import set_all_buttons
from app.config import ROOT, settings
from app.db.session import make_sessions
from app.tunnel import follow_address, keep_tunnel

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("finance-bot")


async def run_bot(sessions) -> None:
    async with Bot(settings.bot_token, default=DefaultBotProperties(parse_mode="HTML")) as bot:
        dp = Dispatcher()
        dp.include_router(make_router(sessions))
        await bot.set_my_commands([BotCommand(command=c, description=t)
                                   for c, t in COMMANDS.items()])

        async def show_app(url: str) -> None:
            await set_all_buttons(bot, sessions, url)
            log.info("Кнопка приложения ведёт на %s", url)

        tunnel = None
        if settings.miniapp_url.startswith("https://"):
            await show_app(settings.miniapp_url)
        elif settings.tunnel_service:
            tunnel = asyncio.create_task(follow_address(show_app))
        elif settings.cloudflared:
            tunnel = asyncio.create_task(keep_tunnel(settings.cloudflared, settings.port, show_app))
        try:
            await dp.start_polling(bot, handle_signals=False)
        finally:
            if tunnel:
                tunnel.cancel()
                await asyncio.gather(tunnel, return_exceptions=True)


async def keep_bot(sessions, pause: float = 10) -> None:
    """Ноутбук может включиться раньше, чем появится интернет."""
    while True:
        try:
            return await run_bot(sessions)
        except TelegramNetworkError:
            log.warning("Нет связи с Telegram, повтор через %s секунд", pause)
            await asyncio.sleep(pause)


def bot_stopped(task: asyncio.Task) -> None:
    if not task.cancelled() and task.exception():
        log.error("Бот остановился: %s", task.exception())


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.sessions = make_sessions(settings.database_url)
    copies = asyncio.create_task(keep_copies())
    task = None
    if settings.bot_token:
        task = asyncio.create_task(keep_bot(app.state.sessions))
        task.add_done_callback(bot_stopped)
    else:
        log.warning("BOT_TOKEN пустой: бот не запущен, приложение никого не пустит")
    yield
    copies.cancel()
    if task:
        task.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await task


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(api_router)


@app.get("/health")
def health():
    return {"ok": True}


dist = ROOT / "miniapp" / "dist"
if dist.exists():
    app.mount("/", StaticFiles(directory=dist, html=True))
