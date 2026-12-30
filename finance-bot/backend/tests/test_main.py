import asyncio

from aiogram.exceptions import TelegramNetworkError

from app import main, tunnel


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
    def run(*states):
        left, restarted = list(states), []

        async def fake_check(url):
            if not left:
                raise asyncio.CancelledError
            return left.pop(0)

        async def go():
            try:
                await tunnel.watch("https://x", lambda: restarted.append(1), pause=0)
            except asyncio.CancelledError:
                pass

        monkeypatch.setattr(tunnel, "check", fake_check)
        asyncio.run(go())
        return bool(restarted)

    assert run("no_dns", "ok", "dead", "dead", "dead")
    assert not run("ok", "dead", "dead", "ok", "dead", "dead")  # короткий сбой
    assert not run(*["offline"] * 50)  # нет интернета: новый адрес не поможет
    assert run(*["no_dns"] * 15) and not run(*["no_dns"] * 14)
