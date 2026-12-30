"""Каждый день одна копия базы и фото. Старые копии удаляются сами."""

import asyncio
import logging
import os
import re
import shutil
import sqlite3
from contextlib import closing
from datetime import date, datetime
from pathlib import Path

from sqlalchemy.engine import make_url

from app.config import settings

log = logging.getLogger("finance-bot")
_DAY = re.compile(r"\d{4}-\d\d-\d\d")


def copies() -> list[Path]:
    """Готовые копии, от старых к новым."""
    folder = settings.copies_dir
    return sorted(p for p in folder.iterdir() if p.is_dir() and _DAY.fullmatch(p.name)) if folder.is_dir() else []


def last_copy() -> datetime | None:
    found = copies()
    return datetime.fromtimestamp((found[-1] / "finance.db").stat().st_mtime).astimezone() if found else None


def make_copy(day: date | None = None) -> Path | None:
    """None, если сегодняшняя копия уже есть. Ошибка, если копия получилась испорченной."""
    source = make_url(settings.database_url)
    if source.get_backend_name() != "sqlite" or not source.database or not Path(source.database).is_file():
        return None
    target = settings.copies_dir / f"{day or date.today():%Y-%m-%d}"
    if target.exists():
        return None
    settings.copies_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    before = copies()
    part = settings.copies_dir / ".part"  # недоделанная копия под именем дня не появится
    shutil.rmtree(part, ignore_errors=True)
    part.mkdir(mode=0o700)
    # Встроенное копирование SQLite: снимок целый, даже если бот в этот момент пишет
    with closing(sqlite3.connect(source.database)) as live, closing(sqlite3.connect(part / "finance.db")) as copy:
        live.backup(copy)
        if (state := copy.execute("PRAGMA integrity_check").fetchone()[0]) != "ok":
            raise RuntimeError(f"копия базы повреждена: {state}")
    (part / "finance.db").chmod(0o600)
    _copy_photos(part / "photos", before[-1] / "photos" if before else None)
    part.rename(target)
    for old in copies()[:-settings.copies_keep]:
        shutil.rmtree(old)
    return target


def _copy_photos(target: Path, previous: Path | None) -> None:
    """Фото не меняются, поэтому вчерашние не копируем заново, а ссылаемся на них."""
    for file in settings.photos_dir.glob("*/*"):
        if file.suffix == ".part":
            continue
        name = file.relative_to(settings.photos_dir)
        (target / name).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        old = previous and previous / name
        try:
            if old and old.is_file() and old.stat().st_size == file.stat().st_size:
                os.link(old, target / name)
            else:
                shutil.copy2(file, target / name)
        except FileNotFoundError:
            continue  # чек удалили, пока шло копирование


async def keep_copies(pause: float = 1800) -> None:
    """Ноутбук могли включить когда угодно, поэтому проверяем каждые полчаса."""
    while True:
        try:
            if made := await asyncio.to_thread(make_copy):
                log.info("Копия базы готова: %s", made)
        except Exception:
            log.exception("Копия базы не получилась")
        await asyncio.sleep(pause)
