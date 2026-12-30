"""PDF, который человек скачал со страницы чека. Чек здесь выдуманный."""

import io

import pytest
from PIL import Image, ImageDraw, ImageFont
from test_api import auth, client  # noqa: F401

from app.core.ocr import BadPhoto, read_photo

LINK = "https://ofd.soliq.uz/check?t=UZ123456789012&r=4821&c=20261215174503"


def make_pdf(title="Savdo cheki/Sotuv", pages=2):
    image = Image.new("L", (1000, 1500), 255)
    draw = ImageDraw.Draw(image)

    def text(x, y, value, size=28, anchor="la"):
        draw.text((x, y), value, 0, ImageFont.load_default(size), anchor)

    text(500, 30, title, anchor="ma")
    text(500, 70, '"TEST SAVDO" MCHJ', anchor="ma")
    for y, value in ((110, "UZ123456789012"), (150, "Chek raqami: 4821"), (190, "15.12.2026 17:45:03")):
        text(30, y, value)
    text(150, 240, "Nomi")
    text(540, 240, "Soni")
    text(800, 240, "Narxi")
    draw.line((30, 285, 970, 285), 180, 2)
    y = 300
    for name, quantity, price, discount in (
            ("Non oq", "1", "4,500.00", "0/0"), ("Sut 3,2% 1L", "2", "28,000.00", "0/0"),
            ("Olma, kg", "1.25", "20,000.00", "1500/0")):
        text(30, y, name)
        text(565, y, quantity, anchor="ma")
        text(970, y, price, anchor="ra")
        for n, (label, value) in enumerate((("QQS qiymati", "482.14"), ("QQS foizi", "12 %"),
                                            ("Chegirma/Boshqa", discount), ("Shtrix kodi", "4780000000017"),
                                            ("Komitent STIR/JSHSHIR", "0"))):
            text(30, y + 50 + n * 28, label, 20)
            text(970, y + 50 + n * 28, value, 20, "ra")
        y += 200
        draw.line((30, y, 970, y), 0, 2)
        y += 15
    text(30, y, "Bank kartalari")
    text(970, y, "51,000.00", anchor="ra")
    text(30, y + 45, "Jami to'lov", 42)
    text(970, y + 45, "51,000.00", 42, "ra")
    out, step = io.BytesIO(), 1500 // pages
    parts = [image.crop((0, i * step, 1000, (i + 1) * step)) for i in range(pages)]
    parts[0].save(out, "PDF", save_all=True, append_images=parts[1:])
    return out.getvalue()


def test_official_pdf():
    photo = read_photo(make_pdf())
    assert [(i.total_tiyin, i.quantity) for i in photo.items] == [(450000, 1), (2800000, 2), (1850000, 1.25)]
    assert photo.items[0].name == "Non oq"
    assert photo.matches and photo.total_tiyin == 5100000 and photo.shop == "TEST SAVDO"
    assert photo.qr.url == LINK and f"{photo.happened_at:%d %H:%M}" == "15 12:45"


@pytest.mark.parametrize("data", [b"%PDF-1.4 broken", make_pdf(title="Qaytarish cheki"), make_pdf()[:3000]])
def test_bad_pdf_is_explained(data):
    with pytest.raises(BadPhoto):
        read_photo(data)


def test_pdf_is_the_same_receipt_as_qr(client):  # noqa: F811
    h = auth(1)
    client.post("/api/consent", headers=h)
    qr = LINK + "&s=777000111222"
    seen = client.post("/api/receipts/check", json={"qr": qr}, headers=h).json()
    pdf = client.post("/api/receipts/photo", content=make_pdf(), headers=h).json()
    assert seen["number"] == pdf["number"] == "4821" and pdf["payment"] == "card"
    assert pdf["discount_tiyin"] == 150000 and not pdf["doubts"]
    body = {"merchant": pdf["shop"], "amount_tiyin": pdf["total_tiyin"], "qr": qr, "items": pdf["items"]}
    assert client.post("/api/transactions", json=body, headers=h).status_code == 201
    assert client.post("/api/receipts/photo", content=make_pdf(), headers=h).status_code == 409
    assert client.post("/api/transactions", json=body | {"qr": LINK}, headers=h).status_code == 409
    other = auth(2)
    client.post("/api/consent", headers=other)
    assert client.post("/api/receipts/photo", content=make_pdf(), headers=other).status_code == 200
