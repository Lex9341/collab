import re

CATEGORIES = {
    "food": "Еда дома",
    "cafe": "Кафе",
    "delivery": "Доставка",
    "transport": "Транспорт",
    "home": "Жильё и связь",
    "health": "Здоровье",
    "clothes": "Одежда",
    "subs": "Подписки",
    "fun": "Развлечения",
    "transfer": "Переводы",
    "fee": "Комиссии",
    "other": "Другое",
}

# Начала слов. Порядок важен: «комиссия за перевод» это комиссия, а не перевод.
_KEYWORDS = {
    "fee": "комисси",
    "delivery": "доставк yandex.eats uzum.tezkor express24 wolt yetkazib",
    "transport": "такси taxi метро metro автобус бензин заправк газ.авто парковк проезд yandex.go"
    " mytaxi avtobus benzin",
    "health": "аптек лекарств врач стоматолог анализ клиник dorixona dori",
    "home": "аренд квартир коммунал свет.за электр интернет связь телефон.оплата ijara internet"
    " beeline ucell uzmobile mobiuz",
    "subs": "подписк netflix spotify youtube icloud premium obuna",
    "cafe": "кафе кофе ресторан обед ужин завтрак плов шашлык лагман самса бургер пицц фастфуд"
    " kafe osh evos kfc coffee",
    "food": "продукт хлеб молоко мясо овощ фрукт базар рынок супермаркет магазин korzinka makro"
    " havas корзинк макро bozor non",
    "clothes": "одежд обув куртк футболк джинс кроссовк платье kiyim",
    "fun": "кино концерт игр театр боулинг steam kino",
    "transfer": "перевод перевел перевёл o'tkazma",
}
_PATTERNS = {
    code: re.compile(
        r"(?<!\w)(?:" + "|".join(re.escape(w).replace(r"\.", r"\W*") for w in words.split()) + ")"
    )
    for code, words in _KEYWORDS.items()
}


def guess_category(merchant: str) -> str:
    text = merchant.lower()
    return next((code for code, p in _PATTERNS.items() if p.search(text)), "other")


def find_category(name: str) -> str | None:
    """Код категории по названию от пользователя: «кафе» -> cafe."""
    name = name.strip().lower()
    return next((c for c, title in CATEGORIES.items() if name in (c, title.lower())), None)
