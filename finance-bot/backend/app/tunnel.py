"""Временный https-адрес через cloudflared. При каждом запуске адрес новый.

Включается он не сразу, бывает и через полчаса. Поэтому туннель лучше держать отдельной службой
(python -m app.tunnel и TUNNEL_SERVICE=1): тогда перезапуск бота адрес не меняет.
"""

import asyncio
import logging
import re
import socket
from collections.abc import Awaitable, Callable

import aiohttp
from aiogram.exceptions import TelegramAPIError

from app.config import settings

log = logging.getLogger("finance-bot")
_URL = re.compile(rb"https://[a-z0-9-]+\.trycloudflare\.com")
# Сколько минут ждать, пока имя появится в DNS. Cloudflare бывает нужно больше 20 минут, а новый
# адрес начинает ожидание сначала: если сдаваться рано, приложение не откроется никогда
NO_DNS_LIMIT = 60


async def _address(http: aiohttp.ClientSession, url: str) -> str | None:
    """IP адреса приложения. Ошибка сети уходит наверх, None значит «имени ещё нет»."""
    async with http.get("https://1.1.1.1/dns-query", headers={"accept": "application/dns-json"},
                        params={"name": url.removeprefix("https://"), "type": "A"}) as response:
        found = (await response.json(content_type=None)).get("Answer") or []
    return next((a["data"] for a in found if a.get("type") == 1), None)


class _Fixed(aiohttp.abc.AbstractResolver):
    """Идём на известный IP: домашний роутер мог запомнить, что адреса нет."""

    def __init__(self, ip: str):
        self.ip = ip

    async def resolve(self, host, port=0, family=socket.AF_INET):
        return [{"hostname": host, "host": self.ip, "port": port, "family": socket.AF_INET,
                 "proto": 0, "flags": 0}]

    async def close(self) -> None: ...


async def check(url: str) -> str:
    """ok, no_app (туннель цел, но бот не отвечает), dead (Cloudflare не видит этот компьютер),
    no_dns (адрес ещё не появился) или offline (нет интернета).

    Имя спрашиваем у 1.1.1.1 напрямую: если спросить роутер слишком рано, он запомнит
    «адреса нет», и телефон в той же сети несколько минут его не откроет.
    """
    timeout = aiohttp.ClientTimeout(total=10)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as http:
            ip = await _address(http, url)
        if not ip:
            return "no_dns"
        connector = aiohttp.TCPConnector(resolver=_Fixed(ip))
        async with (aiohttp.ClientSession(timeout=timeout, connector=connector) as http,
                    http.get(url + "/health") as response):
            if response.status in (502, 503, 504):
                return "no_app"
            return "ok" if response.status == 200 else "dead"
    except (aiohttp.ClientError, TimeoutError, ValueError):
        return "offline"


async def watch(url: str, restart: Callable[[], None], on_url: Callable[[str], Awaitable[None]],
                pause: float = 60) -> None:
    """Сообщает адрес, когда он открылся. Если туннель жив, но оборван, берёт новый адрес."""
    dead = missing = offline = 0
    told = False
    while True:
        await asyncio.sleep(pause)
        state = await check(url)
        dead = dead + 1 if state == "dead" else 0
        missing = missing + 1 if state == "no_dns" else 0
        offline = offline + 1 if state == "offline" else 0
        # Проверить нельзя уже несколько минут: лучше показать адрес так, чем не показать совсем
        if not told and (state == "ok" or offline >= 5):
            try:
                await on_url(url)
                told = True
                log.info("Приложение открывается: %s", url)
            except TelegramAPIError as error:  # в том числе сбой сети
                log.warning("Кнопка не обновилась: %s", error)
        if dead >= 3 or missing >= NO_DNS_LIMIT:
            log.warning("Адрес приложения не работает (%s), создаю новый", state)
            restart()
            return


async def _run_once(program: str, port: int, on_url: Callable[[str], Awaitable[None]]) -> None:
    process = await asyncio.create_subprocess_exec(
        program, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}",
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    guard = None

    def restart() -> None:
        if process.returncode is None:
            process.terminate()

    try:
        async for line in process.stderr:
            found = _URL.search(line)
            if found and not guard and b"api.trycloudflare" not in line:
                url = found[0].decode()
                log.info("Новый адрес, жду, пока он откроется: %s", url)
                guard = asyncio.create_task(watch(url, restart, on_url))
            elif b" ERR " in line:
                log.warning("cloudflared: %s", line.decode(errors="replace").strip()[:200])
    finally:
        if guard:
            guard.cancel()
        if process.returncode is None:
            process.terminate()
        await process.wait()


async def keep_tunnel(program: str, port: int, on_url: Callable[[str], Awaitable[None]]) -> None:
    while True:
        try:
            await _run_once(program, port, on_url)
        except (OSError, ValueError) as error:
            log.error("Туннель не запустился: %s", error)
        log.warning("Туннель остановился, повтор через 15 секунд")
        await asyncio.sleep(15)


# --- туннель отдельной службой ---

async def write_address(url: str) -> None:
    """Служба кладёт открывшийся адрес в файл, бот его оттуда берёт."""
    part = settings.address_file.with_suffix(".part")
    part.write_text(url)
    part.replace(settings.address_file)


async def follow_address(on_url: Callable[[str], Awaitable[None]], pause: float = 5) -> None:
    """Бот следит за файлом. Пока нового адреса нет, кнопка остаётся прежней."""
    last = ""
    while True:
        try:
            url = settings.address_file.read_text().strip()
        except OSError:
            url = ""
        if url != last and _URL.fullmatch(url.encode()):
            try:
                await on_url(url)
                last = url
            except TelegramAPIError as error:
                log.warning("Кнопка не обновилась: %s", error)
        await asyncio.sleep(pause)


async def serve() -> None:
    settings.address_file.unlink(missing_ok=True)  # прежний адрес умер вместе с прошлым запуском
    await keep_tunnel(settings.cloudflared, settings.port, write_address)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    if not settings.cloudflared:
        raise SystemExit("В .env не указан путь CLOUDFLARED")
    asyncio.run(serve())
