"""Данные для главного экрана: дни месяца, сравнение, накопления."""

from datetime import date, datetime

from app.core import service


def test_days_comparison_and_savings(s, user, monkeypatch):
    add = service.add_expense
    assert service.saved_total(s, user) is None
    add(s, user, "такси", 100, happened_at=datetime(2026, 12, 2, 20))  # в Ташкенте уже 3 декабря
    assert service.saved_total(s, user) is None  # доходов нет: остаток не выдумываем
    add(s, user, "зарплата", 1000, happened_at=datetime(2026, 12, 1, 7), direction="income")
    add(s, user, "такси", 30, happened_at=datetime(2026, 11, 5, 7))
    add(s, user, "такси", 7, happened_at=datetime(2026, 11, 25, 7))
    monkeypatch.setattr(service, "today", lambda user: date(2026, 12, 10))
    december = service.month_days(s, user, 2026, 12)
    assert len(december["days"]) == 10 and december["same_days"]
    assert december["days"][2] == {"day": 3, "income_tiyin": 0, "expense_tiyin": 100}
    assert december["before_expense_tiyin"] == 30  # только первые 10 дней ноября
    november = service.month_days(s, user, 2026, 11)
    assert len(november["days"]) == 30 and not november["same_days"]
    assert sum(d["expense_tiyin"] for d in november["days"]) == 37
    assert service.saved_total(s, user) == 1000 - 137
    assert service.saved_total(s, service.give_consent(s, 2)) is None
