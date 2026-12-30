from datetime import date, datetime

import pytest
from test_api import auth, client  # noqa: F401

from app.core import insight, service
from app.core.insight import daily_budget, goal_status, period_report, report_text


@pytest.fixture
def day(monkeypatch):
    """Среда, 16 декабря 2026: до конца месяца 16 дней вместе с сегодняшним."""
    monkeypatch.setattr(service, "today", lambda user: date(2026, 12, 16))
    monkeypatch.setattr(service, "current_month", lambda user: (2026, 12))


def spend(s, user, sums, when, name="такси", **kw):
    return service.add_expense(s, user, name, sums * 100, happened_at=datetime(2026, *when, 7), **kw)


def test_daily_budget(s, user, day):
    assert daily_budget(s, user) is None
    service.set_limit(s, user, "food", 100)
    assert daily_budget(s, user) is None  # лимит на категорию это не месячный бюджет
    service.set_limit(s, user, "total", 1_000_000 * 100)
    spend(s, user, 200_000, (12, 1))
    spend(s, user, 900_000, (11, 30))  # прошлый месяц не считается
    b = daily_budget(s, user)
    assert (b["days_left"], b["norm_tiyin"], b["can_tiyin"]) == (16, 5_000_000, 5_000_000)
    first = spend(s, user, 30_000, (12, 16))
    b = daily_budget(s, user)
    assert b["norm_tiyin"] == 5_000_000 and b["can_tiyin"] == 2_000_000  # норма за день не скачет
    assert insight.day_warning(s, user, [first]) == ""
    over = spend(s, user, 25_000, (12, 16))
    assert "на 5 000 сум больше дневной нормы" in insight.day_warning(s, user, [over])
    more = spend(s, user, 1_000, (12, 16))
    assert insight.day_warning(s, user, [more]) == ""  # предупреждаем один раз
    old = spend(s, user, 800_000, (12, 2))
    assert insight.day_warning(s, user, [old]) == ""  # трата за другой день
    assert "превышен на 56 000 сум" in insight.budget_text(daily_budget(s, user))
    assert daily_budget(s, user)["norm_tiyin"] == 0


def test_goal(s, user):
    assert goal_status(s, user) is None
    insight.set_goal(s, user, "Ноутбук", 5_000_000 * 100)
    g = goal_status(s, user)
    assert g["saved_tiyin"] is None and g["percent"] == 0 and "запишите доход" in insight.goal_text(g)
    spend(s, user, 2_000_000, (12, 1), "зарплата", direction="income")
    spend(s, user, 500_000, (12, 2))
    g = goal_status(s, user)
    assert (g["percent"], g["left_tiyin"]) == (30, 350_000_000)
    assert "Не хватает: 3 500 000 сум" in insight.goal_text(g)
    spend(s, user, 1_700_000, (12, 3))
    g = goal_status(s, user)
    assert g["percent"] == 0 and g["left_tiyin"] == g["goal_tiyin"] and g["saved_tiyin"] < 0
    spend(s, user, 9_000_000, (12, 4), "зарплата", direction="income")
    assert goal_status(s, user)["percent"] == 100 and goal_status(s, user)["left_tiyin"] == 0
    other = service.give_consent(s, 2)
    assert goal_status(s, other) is None
    insight.set_goal(s, user, "", 0)
    assert goal_status(s, user) is None


def test_week_compares_same_number_of_days(s, user, day):
    spend(s, user, 100_000, (12, 15))
    spend(s, user, 60_000, (12, 7))   # понедельник прошлой недели
    spend(s, user, 500_000, (12, 12))  # суббота прошлой недели: ещё не наступившие дни не берём
    r = period_report(s, user, "week")
    assert (r["start"], r["end"]) == (date(2026, 12, 14), date(2026, 12, 16))
    assert (r["before_start"], r["before_end"]) == (date(2026, 12, 7), date(2026, 12, 9))
    assert (r["expense_tiyin"], r["before_expense_tiyin"]) == (10_000_000, 6_000_000)
    assert r["balance_tiyin"] is None  # доход не записан, остаток не выдумываем
    assert any("«Транспорт»: на 40 000 сум больше" in t for t in r["tips"])
    past = period_report(s, user, "week", -1)
    assert past["end"] == date(2026, 12, 13) and past["expense_tiyin"] == 56_000_000
    assert not past["has_before"] and "Сравнить не с чем" in report_text(past)


def test_month_and_day_bounds(s, user, day):
    spend(s, user, 10_000, (11, 16))
    spend(s, user, 70_000, (11, 17))
    # 31 декабря 20:00 UTC в Ташкенте уже 1 января
    service.add_expense(s, user, "ночь", 100, happened_at=datetime(2025, 12, 31, 20))
    r = period_report(s, user, "month")
    assert r["before_expense_tiyin"] == 1_000_000 and r["empty"] and r["tips"] == []
    assert "Записей пока нет" in report_text(r)
    january = period_report(s, user, "month", -11)
    assert january["start"] == date(2026, 1, 1) and january["expense_tiyin"] == 100
    assert period_report(s, user, "day", -29)["start"] == date(2026, 11, 17)
    assert period_report(s, user, "day", -29)["expense_tiyin"] == 7_000_000


def test_short_previous_month(s, user, monkeypatch):
    monkeypatch.setattr(service, "today", lambda user: date(2026, 3, 31))
    r = period_report(s, user, "month")
    assert (r["before_start"], r["before_end"]) == (date(2026, 2, 1), date(2026, 2, 28))


def test_tips(s, user, day):
    spend(s, user, 100_000, (12, 14), "зарплата", direction="income")
    for _ in range(8):
        spend(s, user, 20_000, (12, 15), "кофе")
    tx = spend(s, user, 30_000, (12, 15), "кино")
    tx.verdict = "waste"
    s.commit()
    tips = " ".join(period_report(s, user, "week")["tips"])
    assert "больше доходов на 90 000 сум" in tips
    assert "8 шт., вместе 160 000 сум" in tips and "примерно 80 000 сум" in tips
    assert "«зря» на 30 000 сум" in tips and "160 000 сум" in tips


def test_api(client):  # noqa: F811
    h = auth(1)
    client.post("/api/consent", headers=h)
    assert client.get("/api/report").status_code == 401
    assert client.get("/api/month", headers=h).json()["budget"] is None
    assert client.put("/api/goal", json={"title": " Ноутбук ", "amount_tiyin": 500}, headers=h).status_code == 204
    client.put("/api/limits", json={"category": "total", "amount_tiyin": 100_000_000}, headers=h)
    data = client.get("/api/month", headers=h).json()
    assert data["goal"]["title"] == "Ноутбук" and data["budget"]["norm_tiyin"] > 0
    assert client.get("/api/report?period=day", headers=h).json()["empty"]
    assert client.get("/api/report?period=year", headers=h).status_code == 422
    other = auth(2)
    client.post("/api/consent", headers=other)
    assert client.get("/api/month", headers=other).json()["goal"] is None
