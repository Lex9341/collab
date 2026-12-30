"""Поиск лишних трат. Все суммы считает обычный код."""

from collections import defaultdict
from statistics import median

from app.config import settings
from app.core.categories import KINDS, kind_of
from app.core.money import fmt

# Эти категории сами по себе лишними не называем
PROTECTED = {"food", "health", "home"}


def kind(t) -> str:
    return kind_of(t.merchant, t.category)


def find_waste(current: list, history: list[list]) -> list[dict]:
    """current: расходы месяца. history: прошлые месяцы, от нового к старому."""
    needed = {t.merchant.lower() for month in [current, *history] for t in month
              if t.verdict == "need"}
    used: set[int] = set()
    findings: list[dict] = []

    def add(kind: str, text: str, txs: list) -> None:
        # Одна трата попадает в экономию только один раз
        fresh = [t for t in txs if t.id not in used]
        if fresh:
            used.update(t.id for t in fresh)
            saving = sum(t.amount_tiyin for t in fresh)
            findings.append({"kind": kind, "text": text, "saving_tiyin": saving})

    def candidate(t) -> bool:
        return t.id not in used and t.verdict != "need" and t.merchant.lower() not in needed

    marked = [t for t in current if t.verdict == "waste"]
    if marked:
        total = fmt(sum(t.amount_tiyin for t in marked))
        add("marked", f"Вы отметили «зря»: {len(marked)} шт. на {total}", marked)

    fees = [t for t in current if kind(t) == "fee" and candidate(t)]
    if fees:
        total = fmt(sum(t.amount_tiyin for t in fees))
        add("fee", f"Комиссии: {total}. Можно ли платить без них?", fees)

    previous = {(t.merchant.lower(), t.amount_tiyin) for t in (history[0] if history else [])}
    subs = defaultdict(list)
    for t in current:
        key = (t.merchant.lower(), t.amount_tiyin)
        if key in previous and kind(t) not in PROTECTED | {"transfer"} and candidate(t):
            subs[key].append(t)
    for (_, amount), txs in subs.items():
        # Списание раз в месяц. Частые одинаковые покупки (метро) ловит следующее правило
        if len(txs) == 1:
            add("subscription",
                f"{txs[0].merchant}: {fmt(amount)} второй месяц подряд. Ещё пользуетесь?", txs)

    small = defaultdict(list)
    for t in current:
        if (t.amount_tiyin < settings.small_max_tiyin and candidate(t)
                and kind(t) not in PROTECTED | {"transfer"}):
            small[kind(t)].append(t)
    for code, txs in small.items():
        if len(txs) >= settings.small_min_count:
            total = fmt(sum(t.amount_tiyin for t in txs))
            add("small", f"{KINDS[code][0]}: {len(txs)} мелких покупок на {total}. Нужны все?",
                txs)

    if len(history) >= 3 and all(history[:3]):
        for code in {kind(t) for t in current} - PROTECTED - {"transfer"}:
            now = sum(t.amount_tiyin for t in current if kind(t) == code)
            base = median(sum(t.amount_tiyin for t in m if kind(t) == code)
                          for m in history[:3])
            if base > 0 and now * 100 >= base * (100 + settings.spike_percent):
                # Только подсказка: в экономию не идёт, чтобы не считать траты дважды
                findings.append({
                    "kind": "spike",
                    "text": f"{KINDS[code][0]}: {fmt(now)}, обычно около {fmt(int(base))}",
                    "saving_tiyin": 0,
                })
    return findings
