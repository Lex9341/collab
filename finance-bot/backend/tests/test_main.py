import asyncio

from aiogram.exceptions import TelegramNetworkError

from app import main


def test_bot_waits_for_internet(monkeypatch):
    calls = []

    async def fake_run(sessions):
        calls.append(1)
        if len(calls) < 3:
            raise TelegramNetworkError(method=None, message="нет сети")

    monkeypatch.setattr(main, "run_bot", fake_run)
    asyncio.run(main.keep_bot(None, pause=0))
    assert len(calls) == 3
