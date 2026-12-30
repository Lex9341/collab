"""Диалог в боте: скриншоты Payme → список платежей → «Сохранить / Исправить / Отмена»."""

import asyncio
import itertools
import re
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, time
from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from app.bot.uzum_orders import _kb
from app.core import insight, service
from app.core.categories import category_title
from app.core.entry import BadDate, parse_day
from app.core.money import NO_NAME, SeveralAmounts, fmt, parse_expense
from app.core.payme import NotPayments, Payment, find_saved, read_payments, same_payment, save

HINT = ("Пришлите скриншоты Payme: «История транзакций», открытый платёж или квитанцию. Можно "
        "несколько. Сами скриншоты я не сохраняю.")
_ids = itertools.count(1)
FIELDS = {"name": "название", "price": "сумму", "day": "дату, например 12.12.2026"}


@dataclass
class Entry:
    pay: Payment
    include: bool | None = None  # None — ещё не решили
    old: str = ""
    force: bool = False


@dataclass
class Draft:
    entries: list[Entry] = field(default_factory=list)
    cut: int = 0
    repeated: int = 0
    id: int = field(default_factory=lambda: next(_ids))
    waiting: tuple[str, int] | None = None

    def add(self, found) -> None:
        for p in found.items:
            if any(same_payment(e.pay, p) for e in self.entries):
                self.repeated += 1
            else:
                self.entries.append(Entry(p, None if p.ask else True))
        self.cut += found.cut

    def refresh(self, s, user) -> None:
        for e in self.entries:
            old = None if e.force else find_saved(s, user, e.pay)
            e.old = f"{service.local_time(user, old.happened_at):%d.%m}, «{old.merchant[:40]}»" if old else ""

    @property
    def chosen(self) -> list[Entry]:
        return [e for e in self.entries if e.include and not e.old]

    def question(self) -> tuple[str, int] | None:
        for i, e in enumerate(self.entries):
            if e.old or e.include is False:
                continue
            for what, need in (("price", not e.pay.amount_tiyin), ("way", not e.pay.direction),
                               ("use", e.include is None), ("day", not e.pay.at)):
                if need:
                    return what, i
        return None


def describe(p: Payment) -> str:
    sign = {"income": "+", "expense": "−"}.get(p.direction, "")
    amount = sign + fmt(p.amount_tiyin) if p.amount_tiyin else "сумма не прочиталась"
    when = f", {p.at:%d.%m %H:%M}" if p.at and p.timed else f", {p.at:%d.%m}" if p.at else ""
    return f"{p.name[:60]}: {amount}{when}"


class Payments:
    def __init__(self) -> None:
        self.drafts: dict[int, Draft] = {}
        self.shown: dict[int, int] = {}
        self.locks: dict[int, asyncio.Lock] = {}

    def forget(self, user_id: int) -> None:
        self.drafts.pop(user_id, None)
        self.shown.pop(user_id, None)

    async def take(self, message: Message, data: bytes, s, user) -> bool:
        """True, если это экран Payme. Иначе картинку прочитают как чек."""
        me = message.from_user.id
        async with self.locks.setdefault(me, asyncio.Lock()):
            try:
                found = await asyncio.to_thread(read_payments, data, service.today(user))
            except NotPayments:
                return False
            draft = self.drafts.setdefault(me, Draft())
            draft.add(found)
            if not draft.entries:
                self.forget(me)
                await message.answer("Не нашёл платежей целиком. " + HINT)
                return True
            await self._show(message, s, user, draft)
            return True

    def _view(self, draft: Draft, s, user) -> tuple[str, InlineKeyboardMarkup]:
        draft.refresh(s, user)
        lines = ["<b>Платежи Payme</b>", ""]
        for n, e in enumerate(draft.entries[:40], 1):
            text = escape(describe(e.pay))
            if e.old:
                text = f"<s>{text}</s>\n    похоже, уже записано: {escape(e.old)}"
            elif e.include is False:
                text = f"<s>{text}</s>\n    не учитываю"
            lines.append(f"{n}. {text}")
        for way, title in (("expense", "Расходы"), ("income", "Доходы")):
            total = sum(e.pay.amount_tiyin for e in draft.chosen if e.pay.direction == way)
            lines += ([""] if way == "expense" else []) + [f"<b>{title}: {fmt(total)}</b>"]
        if draft.cut:
            lines += ["", "Часть платежей видна не целиком. Прокрутите историю и пришлите ещё скриншот."]
        if draft.repeated:
            lines += ["", f"Повторы на скриншотах пропустил: {draft.repeated}."]
        key, asked = f"m:{draft.id}", draft.question()
        draft.waiting = None
        last = [("Исправить", f"{key}:edit"), ("Отмена", f"{key}:cancel")]
        if asked:
            what, i = asked
            p = draft.entries[i].pay
            lines += ["", f"❓ {i + 1}. {escape(describe(p))}"]
            skip = ("Не учитывать", f"{key}:off:{i}")
            if what == "price":
                draft.waiting = ("price", i)
                lines.append("Не прочитал сумму целиком. Напишите её, например <code>25000</code>.")
                rows = [[skip], last]
            elif what == "way":
                lines.append("Это доход или расход?")
                rows = [[("Расход", f"{key}:exp:{i}"), ("Доход", f"{key}:inc:{i}")], [skip], last]
            elif what == "use":
                word = "доход" if p.direction == "income" else "расход"
                lines.append(f"Записать как {word}? Спрашиваю, потому что это {escape(p.ask)}.")
                rows = [[(f"Да, {word}", f"{key}:on:{i}"), skip], last]
            else:
                draft.waiting = ("day", i)
                lines.append("Какого числа это было? Напишите, например <code>12.12.2026</code>.")
                rows = [[skip], last]
        elif draft.chosen:
            rows = [[("Сохранить", f"{key}:save")], last]
        else:
            lines += ["", "Записывать нечего."]
            rows = [last]
        return "\n".join(lines), _kb(*rows)

    async def _show(self, message: Message, s, user, draft: Draft) -> None:
        me = message.chat.id
        if old := self.shown.get(me):
            with suppress(TelegramBadRequest):
                await message.bot.edit_message_reply_markup(chat_id=me, message_id=old)
        text, keyboard = self._view(draft, s, user)
        sent = await message.answer(text, reply_markup=keyboard)
        self.shown[me] = getattr(sent, "message_id", 0)

    def register(self, router: Router) -> None:
        def answering(message: Message) -> bool:
            draft = self.drafts.get(message.from_user.id)
            if not (draft and draft.waiting and message.text) or message.text.startswith("/"):
                return False
            # Обычную трату «такси 25000» не перехватываем: ждём только число или дату
            return draft.waiting[0] == "name" or not re.search(
                r"[^\W\d]", re.sub(r"тыс\w*|млн|сум\w*|вчера|позавчера|сегодня", "", message.text.lower()))

        @router.message(answering)
        async def answer(message: Message, s, user):
            draft = self.drafts[message.from_user.id]
            what, index = draft.waiting
            if problem := self._apply(draft.entries[index].pay, what, message.text.strip(), user):
                await message.answer(problem)
                return
            await self._show(message, s, user, draft)

        @router.callback_query(F.data.regexp(r"^m:\d+:\w+(:\w+){0,2}$"))
        async def press(call: CallbackQuery, s, user):
            await call.answer()
            _, number, action, *args = call.data.split(":")
            me = call.from_user.id
            draft = self.drafts.get(me)
            if not draft or draft.id != int(number):
                await call.message.edit_text("Этот список устарел. Пришлите скриншоты ещё раз.")
                return
            key = f"m:{draft.id}"
            index = int(args[0]) if args and args[0].isdigit() else 0
            if index >= len(draft.entries):
                return
            e = draft.entries[index]
            if action == "cancel":
                self.forget(me)
                await call.message.edit_text("Отменил, ничего не записано.")
                return
            if action == "save":
                draft.refresh(s, user)
                if draft.question() or not draft.chosen:
                    await self._redraw(call, draft, s, user)
                    return
                self.forget(me)
                saved = save(s, user, [x.pay for x in draft.chosen])
                await call.message.edit_text(self._saved_text(s, user, saved))
                return
            if action == "edit":
                draft.waiting = None
                rows = [[(f"{n}. {x.pay.name[:45]}", f"{key}:it:{n - 1}")]
                        for n, x in enumerate(draft.entries[:40], 1)]
                await call.message.edit_reply_markup(reply_markup=_kb(*rows, [("Назад", f"{key}:back")]))
                return
            if action == "it":
                choice = (("Это другой платёж, записать", f"{key}:new:{index}") if e.old else
                          ("Не учитывать", f"{key}:off:{index}") if e.include else
                          ("Учитывать", f"{key}:on:{index}"))
                await call.message.edit_text(
                    f"{index + 1}. {escape(describe(e.pay))}\n\nЧто исправить?", reply_markup=_kb(
                        [("Название", f"{key}:fl:{index}:name"), ("Сумма", f"{key}:fl:{index}:price"),
                         ("Дата", f"{key}:fl:{index}:day")],
                        [("Это расход", f"{key}:exp:{index}"), ("Это доход", f"{key}:inc:{index}")],
                        [choice], [("Назад", f"{key}:back")]))
                return
            if action == "fl" and len(args) == 2 and args[1] in FIELDS:
                draft.waiting = (args[1], index)
                await call.message.edit_text(f"«{escape(e.pay.name[:90])}»\nНапишите {FIELDS[args[1]]}.",
                                             reply_markup=_kb([("Назад", f"{key}:back")]))
                return
            if action in ("exp", "inc"):
                e.pay.direction = "income" if action == "inc" else "expense"
            elif action in ("on", "off"):
                e.include = action == "on"
            elif action == "new":
                e.force = e.include = True
            await self._redraw(call, draft, s, user)

    async def _redraw(self, call: CallbackQuery, draft: Draft, s, user) -> None:
        text, keyboard = self._view(draft, s, user)
        with suppress(TelegramBadRequest):  # ничего не изменилось
            await call.message.edit_text(text, reply_markup=keyboard)

    @staticmethod
    def _saved_text(s, user, saved) -> str:
        lines = [f"Записал платежи Payme: {len(saved)}"]
        lines += [f"• {escape(t.merchant[:60])}: {'+' if t.direction == 'income' else '−'}"
                  f"{fmt(t.amount_tiyin)}, {category_title(t.category)}" for t in saved]
        warned = {w["title"]: w["percent"] for t in saved for w in service.limit_warnings(s, user, t)}
        lines += [f"\n⚠️ Лимит «{k}»: использовано {v}%" for k, v in warned.items()]
        if warning := insight.day_warning(s, user, saved):
            lines.append(f"\n⚠️ {warning}")
        return "\n".join(lines)

    @staticmethod
    def _apply(p: Payment, what: str, text: str, user) -> str:
        """Пустая строка, если получилось, иначе что не так."""
        if what == "day":
            try:
                day = parse_day(text, service.today(user))
            except BadDate:
                day = None
            if not day:
                return "Не понял дату или она ещё не наступила. Напишите так: 12.12.2026."
            p.at, p.timed = datetime.combine(day, time(12)), False
        elif what == "price":
            try:
                parsed = parse_expense(text)
            except SeveralAmounts:
                parsed = None
            if not parsed or parsed[0] != NO_NAME:
                return "Напишите только сумму, например 25000."
            p.amount_tiyin = parsed[1]
        else:
            p.name = " ".join(text.split())[:200]
        return ""
