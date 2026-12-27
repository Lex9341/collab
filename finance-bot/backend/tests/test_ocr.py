from app.core.ocr import parse_text

RU = """ООО "KORZINKA"
ИНН: 301234567
Касса: 04
27.12.2026 12:05
1. Хлеб белый
2 x 5 000,00 = 10 000,00
в т.ч. НДС 12% 1 071,43
2. Молоко 3,2% 1л
1 x 14 500,00 = 14 500,00
ИТОГО: 24 500,00
Наличные: 30 000,00
Сдача: 5 500,00"""


def test_two_line_items():
    photo = parse_text(RU)
    assert photo.shop == "KORZINKA"
    assert photo.items == [("Хлеб белый", 1000000), ("Молоко 3,2% 1л", 1450000)]
    assert photo.total_tiyin == 2450000 and photo.matches
    assert photo.happened_at.isoformat() == "2026-12-27T07:05:00"


def test_one_line_items_in_uzbek():
    photo = parse_text("MAKRO MARKET\nNon oq 4 000,00\nTuxum 10 dona 18 000,00\n"
                       "JAMI: 22 000,00\nQQS 12%: 2 357,14\nKarta: 22 000,00")
    assert photo.items == [("Non oq", 400000), ("Tuxum 10 dona", 1800000)] and photo.matches


def test_mismatch_is_visible():
    assert not parse_text("Магазин\nХлеб 5 000,00\nИТОГО 9 000,00").matches


def test_text_without_receipt():
    photo = parse_text("привет\nкак дела")
    assert photo.total_tiyin is None and photo.items == []


def test_tax_number_is_not_a_shop():
    text = "ИНН: 301234567\nКорзинка Навои\nо ВВ 3. Масло 28 000,00\nИТОГО 28 000,00"
    photo = parse_text(text)
    assert photo.shop == "Корзинка Навои" and photo.items == [("Масло", 2800000)]
