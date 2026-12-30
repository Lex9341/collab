"""Фото чеков на диске этого компьютера. Наружу их отдаём только хозяину чека."""

import hashlib
import os
import re
import shutil
import uuid
from pathlib import Path

from app.config import settings

_NAME = re.compile(r"\d+/[0-9a-f]{32}\.(?:jpg|png|webp|pdf|img)")
_KINDS = ((b"\xff\xd8\xff", "jpg"), (b"\x89PNG", "png"), (b"%PDF", "pdf"))
TYPES = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp", "pdf": "application/pdf"}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def put(user_id: int, data: bytes) -> str:
    """Записать файл как есть и вернуть его имя. Недописанного файла под этим именем не будет."""
    kind = next((k for head, k in _KINDS if data.lstrip()[:8].startswith(head)), "img")
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        kind = "webp"
    folder = settings.photos_dir / str(user_id)
    settings.photos_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.mkdir(mode=0o700, exist_ok=True)
    name = f"{uuid.uuid4().hex}.{kind}"
    part = folder / (name + ".part")
    with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
    part.rename(folder / name)
    return f"{user_id}/{name}"


def path(name: str) -> Path | None:
    """Имя приходит из базы, но выйти за пределы папки с фото всё равно не даём."""
    if not name or not _NAME.fullmatch(name):
        return None
    file = settings.photos_dir / name
    return file if file.is_file() else None


def media_type(name: str) -> str:
    return TYPES.get(name.rsplit(".", 1)[-1], "application/octet-stream")


def remove(name: str) -> None:
    if file := path(name):
        file.unlink(missing_ok=True)


def remove_all(user_id: int) -> None:
    shutil.rmtree(settings.photos_dir / str(int(user_id)), ignore_errors=True)
