from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from app.core import service
from app.core.categories import guess_category
from app.core.money import SeveralAmounts, fmt, parse_expense
from app.core.waste import find_waste
from app.db.models import Base


@pytest.mark.parametrize("text,name,sums", [
    ("такси 25000", "такси", 25000),
    ("такси 25 000 сум", "такси", 25000),
    ("25000 такси", "такси", 25000),
    ("продукты 180 тыс", "продукты", 180000),
    ("кофе 30к", "кофе", 30000),
    ("телефон 1.5 млн", "телефон", 1500000),
    ("обед 45,000", "обед", 45000),
    ("кофе 2 25000", "кофе 2", 25000),
    ("аренда 3.500.000", "аренда", 3500000),
    ("хлеб 4 500", "хлеб", 4500),
    ("taksi 20 ming so'm", "taksi", 20000),
    ("10000", "Без названия", 10000),
    ("25 000 кофе", "кофе", 25000),
    ("такси 25'000", "такси", 25000),
    ("такси 25’000 сўм", "такси", 25000),
    ("такси 25 т.", "такси", 25000),
    ("такси 25 тыщ", "такси", 25000),
    ("такси 25 минг", "такси", 25000),
    ("такси 25,5 тыс", "такси", 25500),
    ("такси двадцать пять тысяч", "такси", 25000),
    ("такси сто тысяч сум", "такси", 100000),
    ("полтора миллиона аренда", "аренда", 1500000),
    ("5 млн 200 тыс аренда", "аренда", 5200000),
    ("кафе семь пятниц 90000", "кафе семь пятниц", 90000),
])
def test_parse(text, name, sums):
    assert parse_expense(text) == (name, sums * 100)


@pytest.mark.parametrize("text", ["привет", "", "такси 0", "дом 99999999999999"])
def test_parse_rejects(text):
    assert parse_expense(text) is None


def test_parse_keeps_tiyin():
    assert parse_expense("такси 25 000,50") == ("такси", 2500050)


def test_parse_does_not_guess_between_amounts():
    with pytest.raises(SeveralAmounts):
        parse_expense("такси 25000 обед 40000")


def test_format():
    assert fmt(123456700) == "1 234 567 сум"
    assert fmt(150) == "1,50 сум"


@pytest.mark.parametrize("name,code", [
    ("Такси домой", "transport"), ("комиссия за перевод", "other"), ("Korzinka", "food"),
    ("аптека", "other"), ("нечто", "other"), ("доставка плова", "food"),
    ("интернет", "comm"), ("курсы", "study"), ("netflix", "fun"),
])
def test_category(name, code):
    assert guess_category(name) == code


def test_twenty_expenses_total_and_delete(s, user):
    for i in range(1, 21):
        service.add_expense(s, user, f"трата {i}", i * 1000 * 100)
    report = service.month_report(s, user, *service.current_month(user))
    assert report["total_tiyin"] == 210_000 * 100
    service.set_limit(s, user, "total", 100)
    service.set_category(s, user, service.get_tx(s, user, 1), "food")
    service.delete_user(s, user)
    for table in Base.metadata.sorted_tables:
        assert s.scalar(select(func.count()).select_from(table)) == 0, table.name


def test_month_border_is_tashkent_time(s, user):
    tx = service.add_expense(s, user, "такси", 100)
    tx.happened_at = datetime(2026, 11, 30, 19, 30)  # в Ташкенте уже 1 декабря, 00:30
    s.commit()
    assert service.month_expenses(s, user, 2026, 12) == [tx]
    assert service.month_expenses(s, user, 2026, 11) == []


def test_rule_remembers_category(s, user):
    service.set_category(s, user, service.add_expense(s, user, "Рога", 100), "fun")
    assert service.add_expense(s, user, "рога", 100).category == "fun"


def test_limit_warns_once_per_level(s, user):
    service.set_limit(s, user, "total", 1000)
    warned = [bool(service.limit_warnings(s, user, service.add_expense(s, user, "a", n)))
              for n in (700, 100, 100, 100, 100)]
    assert warned == [False, True, False, True, False]


def test_csv_formula_is_escaped(s, user):
    service.add_expense(s, user, "=1+1", 12345)
    assert "'=1+1;Другое;123,45" in service.export_csv(s, user).decode("utf-8-sig")


def tx(i, merchant, sums, category, verdict=None):
    return SimpleNamespace(id=i, merchant=merchant, amount_tiyin=sums * 100, category=category,
                           verdict=verdict)


def test_waste_counts_each_expense_once():
    current = [tx(i, f"кофе {i}", 20_000, "food") for i in range(8)]
    current[0].verdict = "waste"
    current += [tx(20, "Netflix", 90_000, "fun"), tx(21, "комиссия", 5_000, "other"),
                tx(22, "аренда", 3_000_000, "comm")]
    old = [tx(30, "netflix", 90_000, "fun"), tx(31, "аренда", 3_000_000, "comm")]
    found = {f["kind"]: f["saving_tiyin"] // 100 for f in find_waste(current, [old])}
    # После отметки «зря» остаётся 7 мелких покупок, порог 8 не достигнут
    assert found == {"marked": 20_000, "fee": 5_000, "subscription": 90_000}


def test_waste_small_and_needed():
    current = [tx(i, f"такси {i}", 20_000, "transport") for i in range(8)]
    assert find_waste(current, [])[0]["saving_tiyin"] == 160_000 * 100
    current[0].verdict = "need"
    assert find_waste(current, []) == []


def test_spike_needs_three_months():
    old = [[tx(1, "кино", 100_000, "fun")]] * 3
    now = [tx(9, "концерт", 130_000, "fun")]
    assert [f["kind"] for f in find_waste(now, old)] == ["spike"]
    assert find_waste(now, old[:2]) == []
