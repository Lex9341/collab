"""Цена товара на Uzum Market.

Правила сайта (robots.txt) запрещают роботам поиск и API, а страницы /ru/product/ разрешают.
Поэтому товар ищет человек, а бот читает только ту страницу, ссылку на которую ему прислали.
"""

import re
from dataclasses import dataclass
from html import unescape
from urllib.parse import quote, urljoin, urlsplit

import aiohttp

from app.core.money import MAX_TIYIN

_LINK = re.compile(r"https?://(?:www\.|m\.)?uzum\.uz/(?:(?:ru|uz)/)?product/([\w%-]{1,300})"
                   r"(?:\?[^\s#]*?\bskuId=(\d{1,15}))?", re.IGNORECASE)
_HOSTS = {"uzum.uz", "id.uzum.uz"}  # id.uzum.uz выдаёт гостевую сессию
_MAX_PAGE = 3 * 1024 * 1024


class UzumError(ValueError):
    pass


@dataclass
class Product:
    title: str
    price_tiyin: int
    url: str


def search_url(name: str) -> str:
    """Ссылка для человека, сам бот её не открывает."""
    return "https://uzum.uz/ru/search?query=" + quote(name[:100])


def product_url(text: str) -> str | None:
    """Адрес собираем заново, чтобы бот не мог открыть ничего, кроме товара Uzum."""
    m = _LINK.search(text)
    if not m:
        return None
    return f"https://uzum.uz/ru/product/{m[1]}" + (f"?skuId={m[2]}" if m[2] else "")


def parse_page(html: str, url: str) -> Product:
    meta = {}
    for tag in re.findall(r"<meta\s[^>]*>", html):
        name = re.search(r'property="([^"]+)"', tag)
        content = re.search(r'content="([^"]*)"', tag)
        if name and content:
            meta.setdefault(name[1], unescape(content[1]))
    price = meta.get("product:price:amount", "")
    if meta.get("product:price:currency") != "UZS" or not re.fullmatch(r"\d{1,12}(\.\d+)?", price):
        raise UzumError("Не нашёл цену на этой странице. Возможно, товар закончился.")
    tiyin = round(float(price) * 100)
    if not 0 < tiyin <= MAX_TIYIN:
        raise UzumError("Не нашёл цену на этой странице. Возможно, товар закончился.")
    title = re.sub(r"\s+за \d[\d\s]* сум.*$|\.? Uzum Market$", "", meta.get("og:title", ""))
    return Product(title.strip()[:200] or "Товар Uzum", tiyin, url)


async def fetch_product(url: str) -> Product:
    timeout = aiohttp.ClientTimeout(total=20)
    target = url
    try:
        async with aiohttp.ClientSession(timeout=timeout,
                                         headers={"User-Agent": "finance-bot/1.0"}) as session:
            for _ in range(6):
                parts = urlsplit(target)
                if parts.scheme != "https" or parts.netloc not in _HOSTS:
                    break
                async with session.get(target, allow_redirects=False) as response:
                    if response.status in (301, 302, 303, 307, 308):
                        target = urljoin(target, response.headers.get("Location", ""))
                        continue
                    if response.status == 404:
                        raise UzumError("Такого товара на Uzum уже нет.")
                    if response.status != 200:
                        break
                    page = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        page += chunk
                        if len(page) > _MAX_PAGE:
                            break
                    return parse_page(page.decode("utf-8", "replace"), url)
    except (aiohttp.ClientError, TimeoutError):
        pass
    raise UzumError("Uzum сейчас не отвечает, попробуйте позже.")
