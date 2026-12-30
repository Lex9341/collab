"""Бюджет на сегодня, цель накоплений и отчёты за день, неделю и месяц.

Все суммы и советы считает этот код, без ИИ. Нет данных — нет и вывода.
"""

import calendar
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.core import service
from app.core.categories import CATEGORIES
from app.core.money import fmt
from app.db.models import Goal, Limit, Transaction, User

PERIODS = {"day": "день", "week": "неделю", "month": "месяц"}


# --- сколько можно потратить сегодня ---

def daily_budget(s: Session, user: User) -> dict | None:
    """Остаток месячного лимита делим на оставшиеся дни вместе с сегодняшним.

    Остаток берём на начало дня: иначе после каждой покупки менялась бы сама норма.
    """
    limit = s.scalar(select(Limit).where(Limit.user_id == user.id, Limit.category == "total"))
    if not limit:
        return None
    now = service.today(user)
    days_left = calendar.monthrange(now.year, now.month)[1] - now.day + 1
    txs = service.month_expenses(s, user, now.year, now.month)
    spent = sum(t.amount_tiyin for t in txs)
    today = sum(t.amount_tiyin for t in txs
                if service.local_time(user, t.happened_at).date() == now)
    # До целых сумов вниз, чтобы не обещать лишнего
    norm = max(0, limit.amount_tiyin - (spent - today)) // days_left // 100 * 100
    return {
        "limit_tiyin": limit.amount_tiyin,
        "left_tiyin": limit.amount_tiyin - spent,  # меньше нуля: месячный лимит превышен
        "days_left": days_left,
        "norm_tiyin": norm,
        "today_tiyin": today,
        "can_tiyin": norm - today,  # меньше нуля: сегодня потрачено больше нормы
    }


def budget_text(b: dict) -> str:
    if b["left_tiyin"] < 0:
        return (f"Лимит на месяц превышен на {fmt(-b['left_tiyin'])}. "
                f"До конца месяца дней: {b['days_left']}.")
    head = (f"Сегодня можно потратить ещё {fmt(b['can_tiyin'])}." if b["can_tiyin"] > 0 else
            "На сегодня всё потрачено." if b["can_tiyin"] == 0 else
            f"Сегодня потрачено на {fmt(-b['can_tiyin'])} больше дневной нормы.")
    return (f"{head}\nНорма на день: {fmt(b['norm_tiyin'])}, сегодня потрачено: "
            f"{fmt(b['today_tiyin'])}.\nДо конца месяца осталось {fmt(b['left_tiyin'])}, "
            f"дней: {b['days_left']}.")


def day_warning(s: Session, user: User, txs: list[Transaction]) -> str:
    """Предупреждение, если именно эти траты перевели день за норму."""
    now = service.today(user)
    added = sum(t.amount_tiyin for t in txs if t.direction == "expense"
                and service.local_time(user, t.happened_at).date() == now)
    b = daily_budget(s, user) if added else None
    if not b or not b["can_tiyin"] < 0 <= b["can_tiyin"] + added:
        return ""
    return f"Сегодня потрачено на {fmt(-b['can_tiyin'])} больше дневной нормы ({fmt(b['norm_tiyin'])})."


# --- цель ---

def goal_status(s: Session, user: User) -> dict | None:
    goal = s.scalar(select(Goal).where(Goal.user_id == user.id))
    if not goal:
        return None
    saved = service.saved_total(s, user)
    have = max(0, saved or 0)
    return {
        "title": goal.title, "goal_tiyin": goal.amount_tiyin,
        "saved_tiyin": saved,  # None: доходов ещё нет
        "percent": min(100, have * 100 // goal.amount_tiyin),
        "left_tiyin": max(0, goal.amount_tiyin - have),
    }


def set_goal(s: Session, user: User, title: str, amount_tiyin: int) -> None:
    """Сумма 0 убирает цель."""
    goal = s.scalar(select(Goal).where(Goal.user_id == user.id))
    if amount_tiyin == 0:
        if goal:
            s.delete(goal)
    elif goal:
        goal.title, goal.amount_tiyin = title, amount_tiyin
    else:
        s.add(Goal(user_id=user.id, title=title, amount_tiyin=amount_tiyin))
    s.commit()


def goal_text(g: dict) -> str:
    if g["saved_tiyin"] is None:
        return (f"Цель «{g['title']}»: {fmt(g['goal_tiyin'])}.\nСколько накоплено, пока не знаю: "
                "запишите доход, например «зарплата 3 млн».")
    blocks = g["percent"] // 10
    text = (f"Цель «{g['title']}»: {fmt(g['goal_tiyin'])}\n{'▓' * blocks}{'░' * (10 - blocks)} "
            f"{g['percent']}%\nНакоплено: {fmt(g['saved_tiyin'])}\n")
    return text + (f"Не хватает: {fmt(g['left_tiyin'])}" if g["left_tiyin"] else "Цель достигнута!")


# --- отчёты ---

def _bounds(period: str, day: date) -> tuple[date, date]:
    """Первый день периода и первый день следующего."""
    if period == "day":
        return day, day + timedelta(days=1)
    if period == "week":
        start = day - timedelta(days=day.weekday())
        return start, start + timedelta(days=7)
    start = day.replace(day=1)
    return start, (start + timedelta(days=32)).replace(day=1)


def _between(s: Session, user: User, start: date, end: date) -> list[Transaction]:
    tz = ZoneInfo(user.timezone)
    a, b = (datetime.combine(d, time(), tz).astimezone(UTC).replace(tzinfo=None)
            for d in (start, end))
    return list(s.scalars(select(Transaction).where(
        Transaction.user_id == user.id, Transaction.happened_at >= a, Transaction.happened_at < b)))


def _sums(txs: list[Transaction]) -> tuple[int, int, Counter]:
    categories = Counter()
    for t in txs:
        if t.direction == "expense":
            categories[t.category] += t.amount_tiyin
    income = sum(t.amount_tiyin for t in txs if t.direction == "income")
    return income, sum(categories.values()), categories


def period_report(s: Session, user: User, period: str, offset: int = 0) -> dict:
    """offset 0 — текущий период, -1 — прошлый. Незаконченный период сравниваем с таким же
    числом дней прошлого, иначе в понедельник любая неделя выглядела бы экономной."""
    now = service.today(user)
    start, end = _bounds(period, now)
    for _ in range(-offset):
        start, end = _bounds(period, start - timedelta(days=1))
    before_start, before_end = _bounds(period, start - timedelta(days=1))
    current = end > now
    last = min(end, now + timedelta(days=1))
    if current:
        before_end = min(before_end, before_start + (last - start))
    txs = _between(s, user, start, end)
    income, expense, categories = _sums(txs)
    was = _between(s, user, before_start, before_end)
    before_income, before_expense, before = _sums(was)
    report = {
        "period": period, "start": start, "end": last - timedelta(days=1), "current": current,
        "before_start": before_start, "before_end": before_end - timedelta(days=1),
        "income_tiyin": income, "expense_tiyin": expense,
        "balance_tiyin": income - expense if income else None,  # без дохода остаток неизвестен
        "before_income_tiyin": before_income, "before_expense_tiyin": before_expense,
        "has_before": bool(was),
        "categories": [{"code": c, "title": CATEGORIES[c], "amount_tiyin": a,
                        "previous_tiyin": before[c]} for c, a in categories.most_common()],
        "empty": not txs,
    }
    return report | {"tips": _tips(s, user, report, txs)}


def _tips(s: Session, user: User, r: dict, txs: list[Transaction]) -> list[str]:
    """Простые советы. Каждый опирается на записанные суммы."""
    tips = []
    name = PERIODS[r["period"]]
    spent = r["expense_tiyin"]
    if r["income_tiyin"] and spent > r["income_tiyin"]:
        tips.append(f"Расходы больше доходов на {fmt(spent - r['income_tiyin'])}.")
    if r["has_before"] and r["period"] != "day":  # один день к другому сравнивать рано
        grown = [(c["amount_tiyin"] - c["previous_tiyin"], c) for c in r["categories"]
                 if c["previous_tiyin"] and c["amount_tiyin"] * 100
                 >= c["previous_tiyin"] * (100 + settings.spike_percent)]
        if grown and (top := max(grown, key=lambda g: g[0]))[0] >= settings.tip_min_tiyin:
            tips.append(f"«{top[1]['title']}»: на {fmt(top[0])} больше, чем за прошлый такой же "
                        "срок. Посмотрите, что из этого можно было не покупать.")
        if spent and spent < r["before_expense_tiyin"]:
            tips.append(f"Вы потратили на {fmt(r['before_expense_tiyin'] - spent)} меньше, "
                        "чем раньше. Так держать.")
    small = [t for t in txs if t.direction == "expense" and t.verdict != "need"
             and t.amount_tiyin < settings.small_max_tiyin]
    if r["period"] != "day" and small:
        code, count = Counter(t.category for t in small).most_common(1)[0]
        if count >= settings.small_min_count:
            total = sum(t.amount_tiyin for t in small if t.category == code)
            tips.append(f"Мелкие покупки «{CATEGORIES[code]}»: {count} шт., вместе {fmt(total)}. "
                        "Если убрать каждую вторую, останется примерно "
                        f"{fmt(total // 2 // 100_000 * 100_000)}.")
    if waste := sum(t.amount_tiyin for t in txs if t.verdict == "waste"):
        tips.append(f"Вы сами отметили «зря» на {fmt(waste)}. Без этого за {name} вышло бы "
                    f"{fmt(spent - waste)}.")
    if r["categories"] and r["period"] != "day" and len(r["categories"]) > 1:
        top = r["categories"][0]
        percent = top["amount_tiyin"] * 100 // spent
        if percent >= 50:
            tips.append(f"Больше половины трат ({percent}%) — это «{top['title']}». "
                        "Поставьте на эту категорию отдельный лимит.")
    if r["current"] and (b := daily_budget(s, user)):
        if b["left_tiyin"] < 0:
            tips.append(f"Лимит на месяц превышен на {fmt(-b['left_tiyin'])}.")
        elif b["can_tiyin"] < 0:
            tips.append(f"Сегодня уже больше дневной нормы на {fmt(-b['can_tiyin'])}. "
                        "Крупные покупки лучше отложить.")
    return tips


def _days(start: date, end: date) -> str:
    return f"{start:%d.%m.%Y}" if start == end else f"{start:%d.%m}–{end:%d.%m.%Y}"


def report_text(r: dict) -> str:
    title = f"Отчёт за {PERIODS[r['period']]}, {_days(r['start'], r['end'])}"
    if r["empty"]:
        return f"<b>{title}</b>\n\nЗаписей пока нет."
    lines = [f"<b>{title}</b>", "",
             "Доходы: " + (fmt(r["income_tiyin"]) if r["income_tiyin"] else "не записаны"),
             f"Расходы: {fmt(r['expense_tiyin'])}"]
    if r["balance_tiyin"] is not None:
        lines.append(f"Остаток: {fmt(r['balance_tiyin'])}")
    if r["categories"]:
        lines += ["", "<b>Больше всего</b>"]
        lines += [f"• {c['title']}: {fmt(c['amount_tiyin'])} "
                  f"({c['amount_tiyin'] * 100 // r['expense_tiyin']}%)" for c in r["categories"][:3]]
    before = _days(r["before_start"], r["before_end"])
    lines.append("")
    if r["has_before"]:
        diff = r["expense_tiyin"] - r["before_expense_tiyin"]
        lines.append(f"Сравнение с {before}: расходы " + (
            f"больше на {fmt(diff)}" if diff > 0 else f"меньше на {fmt(-diff)}" if diff else "такие же"))
    else:
        lines.append(f"Сравнить не с чем: за {before} записей нет.")
    if r["tips"]:
        lines += ["", "<b>Советы</b>", *(f"• {t}" for t in r["tips"])]
    return "\n".join(lines)
