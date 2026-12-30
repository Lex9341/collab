import re

CATEGORIES = {
    "food": "Еда",
    "transport": "Транспорт",
    "clothes": "Одежда",
    "comm": "Связь",
    "study": "Учёба",
    "fun": "Развлечения",
    "other": "Другое",
}
INCOME = "income"  # категория доходов, среди категорий трат её нет

# Вид траты точнее категории: по нему ищем лишнее. Вид -> название и категория.
KINDS = {
    "food": ("Еда дома", "food"),
    "cafe": ("Кафе", "food"),
    "delivery": ("Доставка", "food"),
    "transport": ("Транспорт", "transport"),
    "home": ("Жильё", "comm"),
    "comm": ("Связь", "comm"),
    "health": ("Здоровье", "other"),
    "clothes": ("Одежда", "clothes"),
    "study": ("Учёба", "study"),
    "subs": ("Подписки", "fun"),
    "fun": ("Развлечения", "fun"),
    "transfer": ("Переводы", "other"),
    "fee": ("Комиссии", "other"),
    "other": ("Другое", "other"),
}

# Начала слов. Порядок важен: «комиссия за перевод» это комиссия, а не перевод.
_KEYWORDS = {
    "fee": "комисси",
    "delivery": "доставк yandex.eats uzum.tezkor express24 wolt yetkazib",
    "transport": "такси taxi метро metro автобус бензин заправк газ.авто парковк проезд yandex.go"
    " mytaxi avtobus benzin",
    "health": "аптек лекарств врач стоматолог анализ клиник dorixona dori",
    "comm": "интернет связь телефон.оплата internet beeline ucell uzmobile mobiuz",
    "home": "аренд квартир коммунал свет.за электр ijara",
    "study": "учеб учёб курсы университет школ репетитор тетрад канцтовар kitob o'quv",
    "subs": "подписк netflix spotify youtube icloud premium obuna",
    "cafe": "кафе кофе ресторан обед ужин завтрак плов шашлык лагман самса бургер пицц фастфуд"
    " kafe osh evos kfc coffee",
    "food": "продукт хлеб молоко мясо овощ фрукт базар рынок супермаркет магазин korzinka makro"
    " havas корзинк макро bozor non",
    "clothes": "одежд обув куртк футболк джинс кроссовк платье kiyim шапк кепк шарф ботин сапог костюм свитер рубаш штан брюк носк пальто",
    "fun": "кино концерт игр театр боулинг steam kino",
    "transfer": "перевод перевел перевёл o'tkazma",
}
_PATTERNS = {
    code: re.compile(
        r"(?<!\w)(?:" + "|".join(re.escape(w).replace(r"\.", r"\W*") for w in words.split()) + ")"
    )
    for code, words in _KEYWORDS.items()
}


def _guess_kind(merchant: str) -> str:
    text = merchant.lower()
    return next((code for code, p in _PATTERNS.items() if p.search(text)), "other")


def guess_category(merchant: str) -> str:
    return KINDS[_guess_kind(merchant)][1]


def kind_of(merchant: str, category: str) -> str:
    """Вид траты по названию, если он не спорит с категорией, которую выбрал человек."""
    kind = _guess_kind(merchant)
    return kind if KINDS[kind][1] == category else category


def category_title(code: str) -> str:
    return "Доход" if code == INCOME else CATEGORIES[code]


def find_category(name: str) -> str | None:
    """Код категории по названию от пользователя: «учеба» -> study."""
    name = name.strip().lower().replace("ё", "е")
    return next((c for c, title in CATEGORIES.items()
                 if name in (c, title.lower().replace("ё", "е"))), None)
