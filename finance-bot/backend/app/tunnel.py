"""Временный https-адрес через cloudflared. При каждом запуске адрес новый."""

import asyncio
import logging
import re
import socket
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
    """ok, dead (Cloudflare не видит этот компьютер), no_dns или offline (нет интернета)."""
    timeout = aiohttp.ClientTimeout(total=10)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as http:
            ip = await _address(http, url)
        if not ip:
            return "no_dns"
        connector = aiohttp.TCPConnector(resolver=_Fixed(ip))
        async with (aiohttp.ClientSession(timeout=timeout, connector=connector) as http,
                    http.get(url + "/health") as response):
            return "ok" if response.status == 200 else "dead"
    except (aiohttp.ClientError, TimeoutError, ValueError):
        return "offline"


async def watch(url: str, restart: Callable[[], None], pause: float = 60) -> None:
    """Туннель бывает жив, но оборван. Тогда перезапускаем его и получаем новый адрес."""
    dead = missing = 0
    was_ok = False
    while True:
        await asyncio.sleep(pause)
        state = await check(url)
        if state == "offline":
            continue  # без интернета новый туннель не поможет
        if state == "ok" and not was_ok:
            log.info("Приложение открывается: %s", url)
        was_ok = state == "ok"
        dead = dead + 1 if state == "dead" else 0
        missing = missing + 1 if state == "no_dns" else 0
        if dead >= 3 or missing >= 15:
            log.warning("Адрес приложения не работает (%s), создаю новый", state)
            restart()
            return


async def _run_once(program: str, port: int, on_url: Callable[[str], Awaitable[None]]) -> None:
    process = await asyncio.create_subprocess_exec(
        program, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}",
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    publish = guard = None

    def restart() -> None:
        if process.returncode is None:
            process.terminate()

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
                guard = asyncio.create_task(watch(found[0].decode(), restart))
            elif b" ERR " in line:
                log.warning("cloudflared: %s", line.decode(errors="replace").strip()[:200])
    finally:
        for task in (publish, guard):
            if task:
                task.cancel()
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
