"""Диалог в боте: скриншоты «Мои заказы» → список → «Сохранить / Исправить / Отмена»."""

import asyncio
import re
from contextlib import suppress
from datetime import timedelta
from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.core import insight, service
from app.core.entry import BadDate, parse_day
from app.core.money import NO_NAME, SeveralAmounts, fmt, parse_expense
from app.core.orders import NotOrders, looks_like_screenshot, read_orders
from app.core.purchases import Draft, describe, save

HINT = "Пришлите скриншоты экрана «Мои заказы» из Uzum Market, можно несколько. Сами скриншоты я не сохраняю."
_DAY = re.compile(r"[\d./\s-]+|сегодня|вчера|позавчера", re.IGNORECASE)
FIELDS = {"name": "название", "price": "сумму за всё количество", "count": "количество",
          "day": "дату, например 12.12.2026"}


def _kb(*rows) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t, callback_data=d) for t, d in row] for row in rows])


class UzumOrders:
    def __init__(self) -> None:
        self.drafts: dict[int, Draft] = {}
        self.shown: dict[int, int] = {}  # последнее сообщение со списком
        self.locks: dict[int, asyncio.Lock] = {}

    def forget(self, user_id: int) -> None:
        self.drafts.pop(user_id, None)
        self.shown.pop(user_id, None)

    # --- картинки ---

    async def take(self, message: Message, data: bytes, s, user, force: bool = False) -> bool:
        """True, если картинка разобрана как заказы Uzum. Иначе её прочитают как чек."""
        if not force and not looks_like_screenshot(data):
            return False
        me = message.from_user.id
        async with self.locks.setdefault(me, asyncio.Lock()):  # альбом приходит сразу весь
            try:
                screen = await asyncio.to_thread(read_orders, data)
            except NotOrders as error:
                if str(error) or force:
                    await message.answer(str(error) or "Не вижу здесь заказов Uzum. " + HINT)
                    return True
                return False
            draft = self.drafts.setdefault(me, Draft())
            draft.add(screen)
            if not draft.entries:
                await message.answer(self._notes(draft) or "Не нашёл товаров. " + HINT)
                self.forget(me)
                return True
            await self._show(message, s, user, draft)
            return True

    async def take_receipt(self, message: Message, photo, s, user) -> bool:
        """Чек пришёл, пока открыт черновик: берём из него дату."""
        draft = self.drafts.get(message.from_user.id)
        if not draft or not photo.happened_at:
            return False
        day = service.local_time(user, photo.happened_at).date()
        totals = [i.total_tiyin for i in photo.items] or [photo.total_tiyin or 0]
        matched = draft.use_receipt(totals, day, photo.qr)
        if not matched:
            return False
        await message.answer(f"Дату {day:%d.%m.%Y} взял из чека, совпало товаров: {matched}. "
                             "Отдельно этот чек не записываю, чтобы не посчитать покупку дважды.")
        await self._show(message, s, user, draft)
        return True

    # --- показ ---

    @staticmethod
    def _notes(draft: Draft) -> str:
        notes = []
        if draft.hidden:
            notes.append("Товары не раскрыты в заказе №" + ", №".join(sorted(draft.hidden))
                         + ": нажмите в Uzum «Показать товары» и пришлите ещё скриншот.")
        if draft.cut:
            notes.append("Часть товаров видна не целиком. Пришлите скриншот, где они видны полностью.")
        if draft.repeated:
            notes.append(f"Повторы на скриншотах пропустил: {draft.repeated}.")
        return "\n".join(notes)

    def _view(self, draft: Draft, s, user) -> tuple[str, InlineKeyboardMarkup]:
        draft.refresh(s, user)
        lines = ["<b>Покупки Uzum Market</b>", ""]
        for n, e in enumerate(draft.entries[:40], 1):
            text = f"{n}. {escape(describe(e))}"
            if e.old:
                text = f"{n}. <s>{escape(describe(e))}</s>\n    уже записано {e.old}, пропускаю"
            elif e.include is False:
                text = f"{n}. <s>{escape(describe(e))}</s>\n    не учитываю"
            elif not e.item.delivered:
                text += f"\n    статус: {escape(e.item.status or 'не виден')}"
            if e.item.unsure and not e.old:
                text += "\n    ⚠️ прочиталось неуверенно, проверьте"
            lines.append(text)
        lines += ["", f"<b>Итого: {fmt(draft.total_tiyin)}</b>, товаров: {len(draft.chosen)}"]
        if notes := self._notes(draft):
            lines += ["", notes]
        key, asked = f"z:{draft.id}", draft.question()
        draft.waiting = None
        last = [("Исправить", f"{key}:edit"), ("Отмена", f"{key}:cancel")]
        if asked and asked[0] == "status":
            item = draft.entries[asked[1]].item
            lines += ["", f"❓ Статус «{escape(item.status or 'не виден')}». Учесть такие товары в расходах?"]
            rows = [[("Да, учесть", f"{key}:st:{asked[1]}:1"), ("Нет", f"{key}:st:{asked[1]}:0")], last]
        elif asked and asked[0] == "each":
            item = draft.entries[asked[1]].item
            lines += ["", (f"❓ «{escape(item.name[:60])}», {item.quantity} шт. Стоимость "
                          f"{fmt(item.price_tiyin)} — это за штуку или за всё?")]
            rows = [[("За штуку", f"{key}:ea:{asked[1]}:1"), ("За всё", f"{key}:ea:{asked[1]}:0")], last]
        elif asked:
            draft.waiting = ("days", 0)
            count = sum(e.item.day is None for e in draft.chosen)
            lines += ["", f"❓ Когда вы это купили? Даты нет у товаров: {count}.",
                      "Напишите её, например <code>12.12.2026</code>, или пришлите электронный чек.",
                      "Если даты разные, сначала укажите их через «Исправить»."]
            rows = [[("Сегодня", f"{key}:day:0"), ("Вчера", f"{key}:day:1")], last]
        elif draft.chosen:
            rows = [[("Сохранить", f"{key}:save")], last]
        else:
            lines += ["", "Записывать нечего."]
            rows = [last]
        return "\n".join(lines), _kb(*rows)

    async def _show(self, message: Message, s, user, draft: Draft) -> None:
        """Новый список внизу чата, у старого убираем кнопки."""
        me = message.chat.id
        if old := self.shown.get(me):
            with suppress(TelegramBadRequest):
                await message.bot.edit_message_reply_markup(chat_id=me, message_id=old)
        text, keyboard = self._view(draft, s, user)
        sent = await message.answer(text, reply_markup=keyboard)
        self.shown[me] = getattr(sent, "message_id", 0)

    # --- кнопки и ответы ---

    def register(self, router: Router) -> None:
        def answering(message: Message) -> bool:
            draft = self.drafts.get(message.from_user.id)
            if not (draft and draft.waiting and message.text) or message.text.startswith("/"):
                return False
            # Дату бот ждёт сам, без нажатия кнопки, поэтому обычную трату не перехватываем
            return draft.waiting[0] != "days" or bool(_DAY.fullmatch(message.text.strip()))

        @router.message(answering)
        async def answer(message: Message, s, user):
            draft = self.drafts[message.from_user.id]
            what, index = draft.waiting
            problem = self._apply(draft, what, index, message.text.strip(), user)
            if problem:
                await message.answer(problem + " Или нажмите «Отмена» под списком.")
                return
            await self._show(message, s, user, draft)

        @router.callback_query(F.data.regexp(r"^z:\d+:\w+(:\w+){0,2}$"))
        async def press(call: CallbackQuery, s, user):
            await call.answer()
            _, number, action, *args = call.data.split(":")
            me = call.from_user.id
            draft = self.drafts.get(me)
            if not draft or draft.id != int(number):
                await call.message.edit_text("Этот список устарел. Пришлите скриншоты ещё раз.")
                return
            key = f"z:{draft.id}"
            index = int(args[0]) if args and args[0].isdigit() else 0
            if action in ("st", "ea", "it", "fl", "on", "off", "new") and index >= len(draft.entries):
                return
            if action == "cancel":
                self.forget(me)
                await call.message.edit_text("Отменил, ничего не записано.")
                return
            if action == "save":
                draft.refresh(s, user)  # пока список висел, покупку могли записать иначе
                if draft.question() or not draft.chosen:
                    text, keyboard = self._view(draft, s, user)
                    with suppress(TelegramBadRequest):
                        await call.message.edit_text(text, reply_markup=keyboard)
                    return
                self.forget(me)
                saved = save(s, user, draft.purchases(), draft.qr)
                text = f"Записал покупки Uzum: {len(saved)} на {fmt(sum(t.amount_tiyin for t in saved))}\n"
                text += "\n".join(f"• {escape(t.merchant[:60])}: {service.CATEGORIES[t.category]}" for t in saved)
                warned = {}
                for t in saved:
                    warned |= {w["title"]: w["percent"] for w in service.limit_warnings(s, user, t)}
                text += "".join(f"\n\n⚠️ Лимит «{k}»: использовано {v}%" for k, v in warned.items())
                if warning := insight.day_warning(s, user, saved):
                    text += f"\n\n⚠️ {warning}"
                await call.message.edit_text(text)
                return
            if action == "edit":
                rows = [[(f"{n}. {e.item.name[:45]}", f"{key}:it:{n - 1}")]
                        for n, e in enumerate(draft.entries[:40], 1)]
                await call.message.edit_reply_markup(reply_markup=_kb(*rows, [("Назад", f"{key}:back")]))
                return
            if action == "it":
                e = draft.entries[index]
                choice = (("Это другая покупка, записать", f"{key}:new:{index}") if e.old else
                          ("Не учитывать", f"{key}:off:{index}") if e.include else
                          ("Учитывать", f"{key}:on:{index}"))
                await call.message.edit_text(
                    f"{index + 1}. {escape(describe(e))}\n\nЧто исправить?", reply_markup=_kb(
                        [("Название", f"{key}:fl:{index}:name"), ("Сумма", f"{key}:fl:{index}:price")],
                        [("Количество", f"{key}:fl:{index}:count"), ("Дата", f"{key}:fl:{index}:day")],
                        [choice], [("Назад", f"{key}:back")]))
                return
            if action == "fl" and len(args) == 2 and args[1] in FIELDS:
                draft.waiting = (args[1], index)
                await call.message.edit_text(
                    f"«{escape(draft.entries[index].item.name[:90])}»\nНапишите {FIELDS[args[1]]}.",
                    reply_markup=_kb([("Назад", f"{key}:back")]))
                return
            if action == "st" and len(args) == 2:
                draft.set_status(draft.entries[index].item.status, args[1] == "1")
            elif action == "ea" and len(args) == 2:
                draft.entries[index].item.each = args[1] == "1"
            elif action == "day":
                draft.set_day(service.today(user) - timedelta(days=min(index, 1)))
            elif action in ("on", "off"):
                draft.entries[index].include = action == "on"
            elif action == "new":
                draft.entries[index].force = draft.entries[index].include = True
            text, keyboard = self._view(draft, s, user)
            with suppress(TelegramBadRequest):  # ничего не изменилось
                await call.message.edit_text(text, reply_markup=keyboard)

    @staticmethod
    def _apply(draft: Draft, what: str, index: int, text: str, user) -> str:
        """Пустая строка, если получилось, иначе что не так."""
        item = draft.entries[index].item
        if what in ("days", "day"):
            try:
                day = parse_day(text, service.today(user))
            except BadDate:
                day = None
            if not day:
                return "Не понял дату или она ещё не наступила. Напишите так: 12.12.2026."
            if what == "days":
                draft.set_day(day)
            else:
                item.day = day
        elif what == "price":
            try:
                parsed = parse_expense(text)
            except SeveralAmounts:
                parsed = None
            if not parsed or parsed[0] != NO_NAME:
                return "Напишите только сумму, например 45000."
            item.price_tiyin, item.each, item.unsure = parsed[1], False, False
        elif what == "count":
            if not text.isdigit() or not 1 <= int(text) <= 999:
                return "Напишите количество числом, например 2."
            item.quantity, item.each = int(text), None
        else:
            item.name = " ".join(text.split())[:200]
        return ""

