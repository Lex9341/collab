import pytest

from app.core import service
from app.core.uzum import Product, UzumError, parse_page, product_url

PAGE = """<meta property="og:title" content="Молоко &quot;Лактель&quot; 1 л за 12900 сум со скидкой 5%. Uzum Market">
<meta property="product:price:amount" content="12900">
<meta property="product:price:currency" content="UZS">"""


def test_only_uzum_products_are_opened():
    good = "https://uzum.uz/ru/product/moloko-1"
    assert product_url("Смотри https://uzum.uz/uz/product/moloko-1?a=1&skuId=22 тут") == good + "?skuId=22"
    assert product_url("https://uzum.uz/product/moloko-1") == good
    for bad in ("https://uzum.uz.evil.com/product/x", "https://evil.com/?u=uzum.uz/product/x",
                "https://uzum.uz@evil.com/product/x", "https://uzum.uz/ru/search?query=x", "такси 25000"):
        assert product_url(bad) is None


def test_price_from_page():
    product = parse_page(PAGE, "u")
    assert product == Product('Молоко "Лактель" 1 л', 1290000, "u")
    with pytest.raises(UzumError):
        parse_page("<html>нет цены</html>", "u")


def test_price_is_remembered_for_next_receipt(s, user):
    def buy(name, total, quantity):
        tx = service.add_expense(s, user, "Makro", total, None, None, [(name, total, quantity)])
        return service.items_by_tx(s, user, [tx])[tx.id]

    first = buy("Молоко 3,2% 1л", 2900000, 2)
    service.save_uzum_price(s, user, first[0], Product("Молоко", 1290000, "u"))
    row = service.compare_items(s, user, first)[0]
    assert row["unit_tiyin"] == 1450000 and row["uzum"]["cheaper_tiyin"] == 160000
    again = service.compare_items(s, user, buy("Молока 3,2% 1л", 1200000, 1))[0]
    assert again["uzum"]["cheaper_tiyin"] == -90000  # буква прочиталась иначе, товар тот же
    assert service.compare_items(s, user, buy("Молоко 3,2% 2л", 2000000, 1))[0]["uzum"] is None

    report = service.month_report(s, user, *service.current_month(user))
    assert [f["kind"] for f in report["findings"]].count("uzum") == 1

    stranger = service.give_consent(s, 2)
    assert service.compare_items(s, stranger, first)[0]["uzum"] is None
    assert service.get_item(s, stranger, first[0].id) is None
