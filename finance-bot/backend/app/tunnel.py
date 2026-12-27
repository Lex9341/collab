"""Временный https-адрес через cloudflared. При каждом запуске адрес новый."""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable

import aiohttp
from aiogram.exceptions import TelegramAPIError

log = logging.getLogger("finance-bot")
_URL = re.compile(rb"https://[a-z0-9-]+\.trycloudflare\.com")


async def _wait_ready(url: str) -> None:
    """Ждём, пока имя появится в DNS, чтобы кнопка не вела в пустоту.

    Спрашиваем 1.1.1.1 напрямую: если спросить роутер слишком рано, он запомнит
    «адреса нет», и телефон в той же сети несколько минут его не откроет.
    """
    query = {"name": url.removeprefix("https://"), "type": "A"}
    headers = {"accept": "application/dns-json"}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as http:
        for _ in range(20):
            try:
                async with http.get("https://1.1.1.1/dns-query", params=query,
                                    headers=headers) as response:
                    if (await response.json(content_type=None)).get("Answer"):
                        await asyncio.sleep(3)
                        return
            except (aiohttp.ClientError, TimeoutError, ValueError):
                pass
            await asyncio.sleep(2)
    log.warning("Адрес приложения не появился в DNS, кнопку всё равно обновляю")


async def _run_once(program: str, port: int, on_url: Callable[[str], Awaitable[None]]) -> None:
    process = await asyncio.create_subprocess_exec(
        program, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}",
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    publish = None

    async def announce(url: str) -> None:
        await _wait_ready(url)
        while True:
            try:
                return await on_url(url)
            except TelegramAPIError as error:  # в том числе сбой сети
                log.warning("Кнопка не обновилась: %s", error)
                await asyncio.sleep(15)

    try:
        async for line in process.stderr:
            found = _URL.search(line)
            if found and not publish and b"api.trycloudflare" not in line:
                publish = asyncio.create_task(announce(found[0].decode()))
    finally:
        if publish:
            publish.cancel()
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
