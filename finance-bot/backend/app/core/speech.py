"""Голос в текст прямо на этом компьютере: запись никуда не отправляется и не сохраняется."""

import json
import re
import shutil
import subprocess
import threading
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from app.core.money import _WORDS

MODEL = Path(__file__).resolve().parents[2] / "speech" / "vosk-model-small-ru-0.22"
MAX_SECONDS = 30
_lock = threading.Lock()


class BadVoice(ValueError):
    """Не получилось разобрать запись. Текст ошибки можно показать человеку."""


@lru_cache(maxsize=1)
def _model():
    import vosk  # загружаем только при первом голосовом: это 200 МБ памяти

    vosk.SetLogLevel(-1)
    return vosk.Model(str(MODEL))


def recognize(data: bytes) -> str:
    if not MODEL.is_dir() or not shutil.which("ffmpeg"):
        raise BadVoice("Голос пока не настроен. Напишите текстом: такси 20000")
    try:
        sound = subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-t", str(MAX_SECONDS), "-i", "pipe:0",
             "-f", "s16le", "-ar", "16000", "-ac", "1", "pipe:1"],
            input=data, capture_output=True, timeout=20, check=True).stdout
    except subprocess.SubprocessError:
        raise BadVoice("Не получилось открыть запись. Попробуйте ещё раз.") from None
    with _lock:
        from vosk import KaldiRecognizer

        listener = KaldiRecognizer(_model(), 16000)
        parts = []
        for start in range(0, len(sound), 8000):
            if listener.AcceptWaveform(sound[start:start + 8000]):  # пауза: часть фразы готова
                parts.append(json.loads(listener.Result())["text"])
        parts.append(json.loads(listener.FinalResult())["text"])
    return " ".join(p for p in parts if p)


_THOUSAND = re.compile(r"тысяч\w*|тыщ\w*")
_MILLION = re.compile(r"миллион\w*|лям\w*")


def _number(words: list[str]) -> tuple[int, int]:
    """Число в начале списка слов: (значение, сколько слов заняло)."""
    total, part, slot, scale, used = Decimal(0), Decimal(0), 4, 10**9, 0
    for word in words:
        step = 1_000_000 if _MILLION.fullmatch(word) else 1000 if _THOUSAND.fullmatch(word) else 0
        if step:
            if step >= scale:
                break
            total, part, slot, scale = total + (part or 1) * step, Decimal(0), 4, step
        elif word in _WORDS:
            value = Decimal(_WORDS[word])
            size = 3 if value >= 100 else 2 if value >= 20 else 1
            # «пять сорок пять» это не одно число: после единиц десятков не бывает
            if size >= slot or (10 <= value < 20 and slot <= 2):
                break
            part, slot = part + value, 1 if value < 20 else size
        else:
            break
        used += 1
    return int(total + part), used


def to_entry_text(speech: str) -> str:
    """«купил ботинки за триста пятьдесят тысяч» -> «ботинки 350000»."""
    words, result, i = speech.lower().replace("полмиллиона", "пятьсот тысяч").split(), [], 0
    while i < len(words):
        value, used = _number(words[i:])
        if used and value >= 1000:
            result.append(str(value))
            i += used
            if i < len(words) and re.fullmatch(r"сум\w*|сун|сом\w*", words[i]):
                i += 1
        else:
            result.append(words[i])
            i += 1
    text = " ".join(result)
    text = re.sub(r"^(вчера |позавчера |сегодня )?(?:я )?(?:купил|потратил|заплатил|отдал|запиши|добавь)[аи]?(?= )",
                  r"\1", text).strip()
    text = re.sub(r"\s(?:за|на|по|в)(?= \d+$)", "", text)  # «ботинки за 350000»
    return re.sub(r"(\d{4,}) (?:за|на) ", r"\1 ", text)  # «20000 на такси»
