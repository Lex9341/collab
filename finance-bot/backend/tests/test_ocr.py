import io

from PIL import Image, ImageDraw, ImageFont

from app.core.ocr import Reading, _combine, parse_text, read_photo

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


def plain(items):
    """Название, сумма и количество без скидок и сомнений."""
    return [i[:3] for i in items]


def test_two_line_items():
    photo = parse_text(RU)
    assert photo.shop == "KORZINKA"
    assert plain(photo.items) == [("Хлеб белый", 1000000, 2), ("Молоко 3,2% 1л", 1450000, 1)]
    assert photo.total_tiyin == 2450000 and photo.matches
    assert photo.happened_at.isoformat() == "2026-12-27T07:05:00"


def test_one_line_items_in_uzbek():
    photo = parse_text("MAKRO MARKET\nNon oq 4 000,00\nTuxum 10 dona 18 000,00\n"
                       "JAMI: 22 000,00\nQQS 12%: 2 357,14\nKarta: 22 000,00")
    assert plain(photo.items) == [("Non oq", 400000, 1), ("Tuxum 10 dona", 1800000, 1)] and photo.matches


def test_mismatch_is_visible():
    assert not parse_text("Магазин\nХлеб 5 000,00\nИТОГО 9 000,00").matches


def test_text_without_receipt():
    photo = parse_text("привет\nкак дела")
    assert photo.total_tiyin is None and photo.items == []


def test_tax_number_is_not_a_shop():
    text = "ИНН: 301234567\nКорзинка Навои\nо ВВ 3. Масло 28 000,00\nИТОГО 28 000,00"
    photo = parse_text(text)
    assert photo.shop == "Корзинка Навои" and plain(photo.items) == [("Масло", 2800000, 1)]


def test_potato_is_not_a_card_and_pack_size_is_not_a_price():
    photo = parse_text("Картошка\n0,654 x 6 500,00 = 4 251,00\nЧай Ахмад 100г\n"
                       "2*32 700,00 65 400,00\nИТОГО 69 651,00")
    assert plain(photo.items) == [("Картошка", 425100, 0.654), ("Чай Ахмад 100г", 6540000, 2)]
    assert photo.matches


def test_multiplication_sign_read_as_a_digit():
    photo = parse_text("Сахар 1кг\n3413 500,00\t40 500,00\nИТОГО 40 500,00")
    assert plain(photo.items) == [("Сахар 1кг", 4050000, 3)]


def test_tilted_photo_with_shadow():
    font = ImageFont.load_default(30)
    paper = Image.new("L", (760, 640), 240)
    draw = ImageDraw.Draw(paper)
    rows = [("MCHJ \"MAKRO\"", ""), ("Toshkent sh., Navoiy 12", ""), ("Non oq", ""),
            ("2 x 4 000", "8 000"), ("Shakar", ""), ("1 x 13 800", "13 800"),
            ("JAMI TO'LOV:", "21 800"), ("Karta:", "21 800"), ("Xaridingiz uchun rahmat!", "")]
    for i, (left, right) in enumerate(rows):
        draw.text((40, 40 + i * 60), left, font=font, fill=40)
        draw.text((720, 40 + i * 60), right, font=font, fill=40, anchor="ra")
    table = Image.new("L", (1100, 1000), 90)
    table.paste(paper, (170, 180))
    table = table.rotate(6, Image.BICUBIC, fillcolor=90)
    shadow = table.point(lambda v: v * 6 // 10).crop((600, 0, 1100, 1000))
    table.paste(shadow, (600, 0))
    out = io.BytesIO()
    table.save(out, "JPEG")
    photo = read_photo(out.getvalue())
    assert photo.matches and photo.total_tiyin == 2180000
    assert [i.quantity for i in photo.items] == [2, 1]


def test_numbered_receipt_with_grams_discount_and_bonuses():
    photo = parse_text("""1. Sut tetra 1L
2dona*17 450,00 = 34 900,00
Молоко тетра 1л
Shu jumladan QQS 12%: 3 739,29
2. * Banan, kg
512g*17,500 - 460,00 = 8 500,00
* Бананы, вес
8 960,00 - 460,00 (chegirma)
3. Non 600g
Хлеб 600г
TO'LOV UCHUN:\t53 400,00
BONUSLAR
Jami qo'shildi: 1 234,56""")
    assert plain(photo.items[:2]) == [("Sut tetra 1L", 3490000, 2), ("Banan, kg", 850000, 0.512)]
    assert plain(photo.items)[2] == ("Non 600g", 0, 1)  # цена не прочиталась, но товар не потерян
    assert photo.total_tiyin == 5340000


def test_lost_price_is_marked_as_computed():
    rows = [[(word, 90, (i * 100, y * 40, i * 100 + 90, y * 40 + 30))
             for i, word in enumerate(line.split())] for y, line in enumerate(
        ("1. Sut 34.900,00", "2. Non 990,00", "3. Choy 8.500,00", "JAMI 71.390,00",
         "Karta 71.390,00"))]
    photo = _combine([Reading("uzb+eng", rows), Reading("uzb+eng", rows)], "uzb+eng")
    assert [i.total_tiyin for i in photo.items] == [3490000, 2799000, 850000]
    assert photo.guessed == "Non" and not photo.matches


def test_two_errors_do_not_cancel_out():
    def reading(bread, butter):
        lines = (f"Non {bread}", f"Yog {butter}", "Choy 45.000,00", "JAMI 78.900,00", "Karta 78.900,00")
        return Reading("uzb+eng", [
            [(word, 90, (i * 100, y * 40, i * 100 + 90, y * 40 + 30))
             for i, word in enumerate(line.split())] for y, line in enumerate(lines)])
    photo = _combine([reading("5.900,00", "28.900,00"), reading("5.000,00", "28.900,00"),
                      reading("5.000,00", "28.900,00")], "uzb+eng")
    assert [i.total_tiyin for i in photo.items] == [500000, 2890000, 4500000] and photo.matches
