import asyncio

from aiogram.exceptions import TelegramNetworkError

from app import main, tunnel
from app.config import settings


def test_bot_waits_for_internet(monkeypatch):
    calls = []

    async def fake_run(sessions):
        calls.append(1)
        if len(calls) < 3:
            raise TelegramNetworkError(method=None, message="нет сети")

    monkeypatch.setattr(main, "run_bot", fake_run)
    asyncio.run(main.keep_bot(None, pause=0))
    assert len(calls) == 3


def test_dead_tunnel_is_restarted(monkeypatch):
    seen = []

    def run(*states):
        left, restarted, told = list(states), [], []

        async def tell(url):
            told.append(url)

        async def fake_check(url):
            if not left:
                raise asyncio.CancelledError
            return left.pop(0)

        async def go():
            try:
                await tunnel.watch("https://x", lambda: restarted.append(1), tell, pause=0)
            except asyncio.CancelledError:
                pass

        monkeypatch.setattr(tunnel, "check", fake_check)
        asyncio.run(go())
        seen.append(told)
        return bool(restarted)

    assert run("no_dns", "ok", "dead", "dead", "dead")
    assert not run("ok", "dead", "dead", "ok", "dead", "dead")  # короткий сбой
    assert not run(*["offline"] * 50)  # нет интернета: новый адрес не поможет
    assert run(*["no_dns"] * 60) and not run(*["no_dns"] * 59)
    assert not run(*["ok"], *["no_app"] * 50)  # бот перезапускается: адрес бережём
    seen.clear()
    run("no_dns", "no_dns")
    run("no_dns", "ok", "ok", "dead", "ok")
    run(*["offline"] * 6)
    assert seen == [[], ["https://x"], ["https://x"]]  # кнопку меняем один раз и на живой адрес


def test_bot_takes_address_from_the_tunnel_service(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "address_file", tmp_path / "address.txt")
    shown, first, second = [], "https://one-two.trycloudflare.com", "https://three.trycloudflare.com"

    async def show(url):
        shown.append(url)
        if len(shown) == 1:
            raise TelegramNetworkError(method=None, message="нет сети")  # повторит сам

    async def go():
        task = asyncio.create_task(tunnel.follow_address(show, pause=0.001))
        for text in ("", first, "https://evil.example", second):
            await tunnel.write_address(text)
            await asyncio.sleep(0.05)
        task.cancel()

    asyncio.run(go())
    assert shown == [first, first, second]
