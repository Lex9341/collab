"""Диалог в боте: чек → проверка → «Сохранить / Исправить / Отмена», история чеков."""

import re
from contextlib import suppress
from html import escape
from time import time

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, FSInputFile, InlineKeyboardMarkup, Message
from sqlalchemy import select

from app.bot.uzum_orders import _kb
from app.core import insight, photos, receipts, service
from app.core.categories import CATEGORIES, category_title
from app.core.entry import BadDate
from app.core.money import MAX_TIYIN, NO_NAME, SeveralAmounts, fmt, parse_expense
from app.core.receipts import Card, Gone, Item, SameReceipt, item_text
from app.db.models import ReceiptDraft

WAIT = 3600  # через час ответ на вопрос уже не ждём, чтобы не перехватить обычную трату
LIMIT = 3500  # в сообщение Telegram входит 4096 знаков
PAGE = 20
ASK = {
    "shop": "Не вижу названия магазина. Напишите его.",
    "day": "Не вижу дату покупки. Напишите её, лучше со временем: <code>30.12.2026 18:40</code>.",
    "total": "Не вижу итоговую сумму. Напишите её, например <code>87500</code>.",
    "payment": "Не вижу способ оплаты. Чем вы платили?",
}
EDIT = {
    "shop": "Напишите название магазина.",
    "day": "Напишите дату и время покупки, например <code>30.12.2026 18:40</code>.",
    "total": "Напишите итог чека, например <code>87500</code>.",
    "discount": "Напишите скидку на весь чек, например <code>5000</code>. Если скидки нет, напишите 0.",
    "new": "Напишите товар и сумму за него, например <code>хлеб 4500</code>.",
}
EDIT_ITEM = {
    "name": "Напишите название товара.",
    "price": "Напишите сумму за всё количество, как в чеке справа, уже со скидкой.",
    "count": "Напишите количество или вес, например <code>2</code> или <code>1,25</code>. Сумма останется прежней.",
}


def money(text: str) -> int | None:
    """Только сумма, без других слов."""
    try:
        parsed = parse_expense(text)
    except SeveralAmounts:
        return None
    return parsed[1] if parsed and parsed[0] == NO_NAME else None


def item_line(n: int, i: Item) -> str:
    mark = "❓ " if i.doubt or not i.total_tiyin else ""
    return f"{n}. {mark}{escape(i.name[:80])}: {item_text(i)}"


def card_text(s, user, card: Card, title: str) -> str:
    """Чек целиком. Если не помещается в сообщение, остальные товары видны в «Исправить»."""
    def value(name: str, text: str) -> str:
        return f"{text} ❓" if name in card.doubts else text

    category = card.category or service.pick_category(s, user, card.shop, [i.name for i in card.items])
    foot = [""]
    if card.discount_tiyin:
        foot.append(f"Скидка: {value('discount', fmt(card.discount_tiyin))}")
    foot += [f"<b>Итог: {value('total', fmt(card.total_tiyin)) if card.total_tiyin else 'не видно'}</b>",
             f"Оплата: {receipts.PAYMENTS.get(card.payment, 'не указана')}",
             f"Категория: {category_title(category)}"]
    head = [f"<b>{title}</b>", f"Магазин: {value('shop', escape(card.shop)) if card.shop else 'не указан'}",
            f"Дата: {value('day', receipts.when_text(user, card))}"
            + ("" if card.timed or not card.happened_at else ", время не видно")]
    if card.link:
        head.append(f"Номер чека: {card.link.number}")
    head.append("")
    lines, size = [], len("\n".join(head + foot))
    for n, i in enumerate(card.items, 1):
        line = item_line(n, i)
        size += len(line) + 1
        if size > LIMIT:
            lines.append(f"…и ещё товаров: {len(card.items) - n + 1}. Они сохранятся тоже, посмотреть: "
                         "«Исправить» → «Товары».")
            break
        lines.append(line)
    return "\n".join([*head, *(lines or ["Товаров не видно."]), *foot])


def sums_text(card: Card) -> str:
    if not card.items or not card.total_tiyin or not all(i.total_tiyin for i in card.items):
        return ""
    if gap := receipts.difference(card):
        goods = sum(i.total_tiyin for i in card.items)
        return (f"⚠️ Не сходится: товаров на {fmt(goods)}"
                + (f", скидка {fmt(card.discount_tiyin)}" if card.discount_tiyin else "")
                + f", итог {fmt(card.total_tiyin)}. Разница {fmt(abs(gap))}.")
    return "✅ Сумма товаров сошлась с итогом."


class Receipts:
    def __init__(self, keyboard) -> None:
        self.keyboard = keyboard  # кнопки под записанной тратой
        self.searches: dict[int, str] = {}  # последний поиск, чтобы листать страницы

    def forget(self, user_id: int) -> None:
        self.searches.pop(user_id, None)

    # --- новый чек ---

    async def take(self, message: Message, photo, data: bytes, s, user) -> None:
        card = receipts.from_photo(photo)
        if same := receipts.find_same(s, user, card, photos.digest(data)):
            text = "Этот чек уже сохранён, второй раз не записываю.\n" + self._short(user, same)
            rows = [[("Открыть чек", f"h:o:{same.id}")]]
            if receipts.can_attach(s, user, same):
                draft = receipts.new_draft(s, user, card, data)
                text += "\n\nФото к нему не было. Добавить это фото? Товары и суммы не изменятся."
                rows.insert(0, [("Добавить фото", f"q:{draft.id}:attach:{same.id}"), ("Не надо", f"q:{draft.id}:no")])
            await message.answer(text, reply_markup=_kb(*rows))
            return
        draft = receipts.new_draft(s, user, card, data)
        await self.show(message, draft, s, user)

    async def show(self, message: Message, draft: ReceiptDraft, s, user, note: str = "") -> None:
        text, keyboard = self._view(draft, s, user)
        await message.answer(note + text, reply_markup=keyboard)

    async def _redraw(self, call: CallbackQuery, draft: ReceiptDraft, s, user) -> None:
        text, keyboard = self._view(draft, s, user)
        with suppress(TelegramBadRequest):  # ничего не изменилось
            await call.message.edit_text(text, reply_markup=keyboard)

    def _view(self, draft: ReceiptDraft, s, user) -> tuple[str, InlineKeyboardMarkup]:
        card, key = Card.load(draft.data), f"q:{draft.id}"
        text = card_text(s, user, card, "Исправляем чек" if draft.transaction_id else "Проверьте чек")
        if sums := sums_text(card):
            text += "\n\n" + sums
        lost = receipts.missing(card)
        rows = []
        card.waiting = ""
        if lost:
            what = lost[0]
            text += "\n\n❓ " + self._question(card, what)
            if what == "payment":
                rows += [[("Карта", f"{key}:pay:card"), ("Наличные", f"{key}:pay:cash")],
                         [(receipts.PAYMENTS["mixed"], f"{key}:pay:mixed"), ("Не знаю", f"{key}:skip:payment")]]
            else:
                card.waiting, card.asked_at = what, time()
                if what == "shop":
                    rows.append([("Не видно", f"{key}:skip:shop")])
                elif what.startswith("price:"):
                    index = int(what[6:])
                    if rest := receipts.rest_price(card, index):
                        rows.append([(f"Да, {fmt(rest)}", f"{key}:rest:{index}:{rest}")])
                    rows.append([("Не знаю цену", f"{key}:skip:{what}"), ("Убрать товар", f"{key}:del:{index}")])
        elif any(i.doubt for i in card.items) or card.doubts:
            text += "\n\nЗнаком ❓ отмечено то, что прочиталось неуверенно. Сравните с чеком."
        receipts.store(s, draft, card)
        return text, _kb(*rows, [("Сохранить", f"{key}:save"), ("Исправить", f"{key}:edit")],
                         [("Отмена", f"{key}:no")])

    @staticmethod
    def _question(card: Card, what: str) -> str:
        if not what.startswith("price:"):
            return ASK[what]
        index = int(what[6:])
        text = (f"{index + 1}. «{escape(card.items[index].name[:80])}»: не вижу цену. "
                "Напишите сумму за этот товар, например <code>4500</code>.")
        if rest := receipts.rest_price(card, index):
            text += f" До итога не хватает ровно {fmt(rest)}, это она?"
        return text

    @staticmethod
    def _short(user, tx) -> str:
        when = service.local_time(user, tx.happened_at)
        return f"«{escape(tx.merchant[:60])}», {fmt(tx.amount_tiyin)}, {when:%d.%m.%Y}"

    # --- правка полей ---

    def _fields(self, draft: ReceiptDraft, card: Card) -> InlineKeyboardMarkup:
        key = f"q:{draft.id}"
        return _kb(
            [("Магазин", f"{key}:set:shop"), ("Дата и время", f"{key}:set:day")],
            [("Итог", f"{key}:set:total"), ("Скидка", f"{key}:set:discount")],
            [("Оплата", f"{key}:pays"), ("Категория", f"{key}:cats")],
            [(f"Товары ({len(card.items)})", f"{key}:items:0")],
            [("Назад", f"{key}:back")])

    @staticmethod
    def _items(draft: ReceiptDraft, card: Card, page: int) -> InlineKeyboardMarkup:
        key, start = f"q:{draft.id}", page * PAGE
        def title(n: int, i: Item) -> str:
            price = fmt(i.total_tiyin) if i.total_tiyin else "нет цены"
            return f"{'❓ ' if i.doubt or not i.total_tiyin else ''}{n}. {i.name[:32]} · {price}"

        rows = [[(title(n, i), f"{key}:item:{n - 1}")]
                for n, i in enumerate(card.items[start:start + PAGE], start + 1)]
        steps = ([("‹", f"{key}:items:{page - 1}")] if page else []) + (
            [("›", f"{key}:items:{page + 1}")] if len(card.items) > start + PAGE else [])
        return _kb(*rows, *([steps] if steps else []),
                   [("Добавить товар", f"{key}:set:new"), ("Назад", f"{key}:back")])

    @staticmethod
    def _apply(card: Card, what: str, text: str, user) -> str:
        """Записать ответ человека в карточку. Пустая строка, если получилось, иначе что не так."""
        name, _, number = what.partition(":")
        index = int(number) if number else -1
        if index >= len(card.items):
            return "Этого товара в чеке уже нет."
        if name == "day":
            try:
                found = receipts.parse_when(text, user)
            except BadDate:
                found = None
            if not found:
                return "Не понял дату или она ещё не наступила. Напишите так: 30.12.2026 18:40."
            card.happened_at, card.timed = found[0].isoformat(), found[1]
        elif name in ("total", "price", "discount"):
            zero = name == "discount" and text.lower() in ("0", "нет")
            amount = 0 if zero else money(text)
            if amount is None:
                return "Напишите только сумму, например 25000."
            if name == "price":
                card.items[index].total_tiyin, card.items[index].discount_tiyin = amount, 0
                card.items[index].doubt = ""
            elif name == "total":
                card.total_tiyin = amount
            else:
                card.discount_tiyin = amount
        elif name == "count":
            m = re.fullmatch(r"(\d{1,5}(?:[.,]\d{1,4})?)\s*(?:шт|кг|kg|l|л)?\.?", text.lower())
            if not m or not float(m[1].replace(",", ".")):
                return "Напишите число, например 2 или 1,25."
            card.items[index].quantity = float(m[1].replace(",", "."))
            card.items[index].doubt = "" if card.items[index].doubt == "quantity" else card.items[index].doubt
        elif name == "new":
            try:
                parsed = parse_expense(text)
            except SeveralAmounts:
                parsed = None
            if not parsed or parsed[0] == NO_NAME:
                return "Напишите название и сумму, например: хлеб 4500."
            if len(card.items) >= 100:
                return "В одном чеке не больше 100 товаров."
            card.items.append(Item(*parsed))
        elif name == "name":
            card.items[index].name = " ".join(text.split())[:200]
        else:
            card.shop = " ".join(text.split())[:200]
        card.settle(what)
        return ""

    # --- запись ---

    def _confirm(self, draft: ReceiptDraft, card: Card, s, user) -> tuple[str, InlineKeyboardMarkup] | None:
        """О чём спросить перед записью. None — можно записывать сразу."""
        key = f"q:{draft.id}"
        tx = service.get_tx(s, user, draft.transaction_id) if draft.transaction_id else None
        notes = [f"• {escape(c)}" for c in receipts.concerns(s, user, card, tx)]
        if tx:
            diff = [f"• {escape(c)}" for c in receipts.changes(user, receipts.from_tx(s, user, tx), card)]
            text = "<b>Изменить сохранённый чек?</b>\n" + "\n".join(diff)
            text += "\n\n⚠️ Проверьте:\n" + "\n".join(notes) if notes else ""
            yes = "Да, изменить"
        elif notes:
            text = "<b>Перед записью проверьте:</b>\n" + "\n".join(notes) + "\n\nСохранить так?"
            yes = "Да, сохранить"
        else:
            return None
        if len(text) > LIMIT:
            text = text[:text.rfind("\n", 0, LIMIT)] + "\n…"
        return text, _kb([(yes, f"{key}:ok:{card.stamp}")],
                         [("Исправить", f"{key}:edit"), ("Назад", f"{key}:back"), ("Отмена", f"{key}:no")])

    def _write(self, draft: ReceiptDraft, card: Card, s, user) -> tuple[str, InlineKeyboardMarkup]:
        try:
            if draft.transaction_id:
                tx = receipts.change(s, user, service.get_tx(s, user, draft.transaction_id), card, draft)
                text = receipts.saved_text(s, user, tx, "✅ Изменено")
            else:
                tx = receipts.save(s, user, card, draft)
                text = receipts.saved_text(s, user, tx, "✅ Сохранено")
                if "big" in service.tx_flags(s, user, [tx])[tx.id]:
                    text += "\n\n❗ Необычно большая трата для этой категории."
        except SameReceipt as error:
            return ("Этот чек уже сохранён, второй раз не записываю.\n"
                    + (self._short(user, error.tx) if error.tx else ""), _kb([("Мои чеки", "h:p:0")]))
        except Gone:
            return "Этот чек уже обработан.", _kb([("Мои чеки", "h:p:0")])
        for item in service.limit_warnings(s, user, tx):
            text += f"\n\n⚠️ Лимит «{item['title']}»: использовано {item['percent']}%"
        if warning := insight.day_warning(s, user, [tx]):
            text += f"\n\n⚠️ {warning}"
        return text, self.keyboard(tx)

    # --- история ---

    def _list(self, s, user, query: str, page: int) -> tuple[str, InlineKeyboardMarkup | None]:
        found = receipts.history(s, user, query)
        waiting = receipts.drafts(s, user) if not query else []
        page = min(page, max(0, (len(found) - 1) // 8))
        lines = [f"<b>Чеки{f' по запросу «{escape(query[:60])}»' if query else ''}: {len(found)}</b>"]
        rows = []
        for tx, hits in found[page * 8:page * 8 + 8]:
            when = service.local_time(user, tx.happened_at)
            lines += [f"• {when:%d.%m.%Y}, {escape(tx.merchant[:40])}: {fmt(tx.amount_tiyin)}",
                      *(f"    {escape(i.name[:50])}: {fmt(i.total_tiyin)}" for i in hits[:3])]
            rows.append([(f"{when:%d.%m.%y} · {tx.merchant[:24]} · {fmt(tx.amount_tiyin)}", f"h:o:{tx.id}")])
        steps = ([("‹ Новее", f"h:p:{page - 1}")] if page else []) + (
            [("Раньше ›", f"h:p:{page + 1}")] if len(found) > page * 8 + 8 else [])
        if steps:
            rows.append(steps)
        for d in waiting[:5]:
            card = Card.load(d.data)
            rows.append([(f"Не сохранён: {card.shop[:20] or 'чек'}, {fmt(card.total_tiyin)}", f"h:r:{d.id}")])
        if not found:
            lines.append("Ничего не нашлось." if query else "Пока нет чеков. Пришлите фото первого.")
        lines += ["", "Поиск по магазину, товару или дате:", "<code>/history молоко</code>",
                  "<code>/history 30.12.2026</code>", "<code>/history декабрь</code>"]
        return "\n".join(lines), _kb(*rows) if rows else None

    def _open(self, s, user, tx) -> tuple[str, InlineKeyboardMarkup]:
        card, receipt = receipts.from_tx(s, user, tx), receipts.get_receipt(s, user, tx)
        photo = [("Фото", f"h:f:{tx.id}")] if receipt and photos.path(receipt.photo) else []
        text = card_text(s, user, card, "Чек")
        if not photo:
            text += "\nФото к этому чеку нет."
        return text, _kb([*photo, ("Исправить", f"h:e:{tx.id}"), ("Удалить", f"x:{tx.id}")],
                         [("К списку", "h:p:0")])

    def register(self, router: Router) -> None:
        async def answering(message: Message, s, user) -> bool | dict:
            """Человек отвечает на вопрос о чеке. Обычную трату «такси 25000» не перехватываем."""
            if not message.text or message.text.startswith("/"):
                return False
            waiting = [d for d in s.scalars(select(ReceiptDraft).where(ReceiptDraft.user_id == user.id))
                       if d.data.get("waiting") and time() - d.data.get("asked_at", 0) < WAIT]
            # Чеков может быть несколько: отвечают на вопрос, который видели последним
            for draft in sorted(waiting, key=lambda d: d.data["asked_at"], reverse=True):
                what = draft.data["waiting"]
                name = what.partition(":")[0]
                if name in ("name", "new"):
                    return {"draft": draft}
                if name == "shop":
                    return {"draft": draft} if not re.search(r"\d{4}|\d\s*тыс", message.text.lower()) else False
                words = re.sub(r"тыс\w*|млн|сум\w*|вчера|позавчера|сегодня|нет|шт|кг", "", message.text.lower())
                return False if re.search(r"[^\W\d]", words) else {"draft": draft}
            return False

        @router.message(answering)
        async def answer(message: Message, s, user, draft: ReceiptDraft):
            card = Card.load(draft.data)
            if problem := self._apply(card, card.waiting, message.text.strip(), user):
                await message.answer(problem)
                return
            receipts.store(s, draft, card)
            await self.show(message, draft, s, user)

        @router.callback_query(F.data.regexp(r"^q:\d+:[a-z]+(:\w+){0,2}$"))
        async def press(call: CallbackQuery, s, user):
            _, number, action, *args = call.data.split(":")
            draft = receipts.get_draft(s, user, int(number))
            if not draft:
                await call.answer()
                await call.message.edit_text("Этот чек уже обработан. Сохранённые чеки: /history")
                return
            card, key = Card.load(draft.data), f"q:{draft.id}"
            arg = args[0] if args else ""
            index = int(arg) if arg.isdigit() and len(arg) < 10 else 0
            if action == "save" and (lost := receipts.missing(card)):
                await call.answer("Сначала ответьте на вопрос под чеком: "
                                  + re.sub(r"<[^>]+>", "", self._question(card, lost[0]))[:140], show_alert=True)
                return
            await call.answer()
            if action == "no":
                editing = draft.transaction_id
                receipts.drop_draft(s, draft)
                await call.message.edit_text(
                    "Ничего не изменил." if editing else "Отменил, чек не записан.")
            elif action == "attach":
                tx = service.get_tx(s, user, index)
                if tx and receipts.can_attach(s, user, tx):
                    receipts.attach(s, user, tx, draft)
                    await call.message.edit_text("✅ Фото добавлено к чеку.",
                                                 reply_markup=_kb([("Открыть чек", f"h:o:{tx.id}")]))
                else:
                    receipts.drop_draft(s, draft)
                    await call.message.edit_text("К этому чеку фото уже есть.")
            elif action in ("save", "ok"):
                if receipts.missing(card):
                    await self._redraw(call, draft, s, user)
                    return
                if draft.transaction_id and not receipts.changes(
                        user, receipts.from_tx(s, user, service.get_tx(s, user, draft.transaction_id)), card):
                    receipts.drop_draft(s, draft)
                    await call.message.edit_text("В чеке ничего не поменялось.")
                    return
                # «Всё верно» действует только для того чека, который человек видел
                question = None if action == "ok" and arg == card.stamp else self._confirm(draft, card, s, user)
                text, keyboard = question or self._write(draft, card, s, user)
                with suppress(TelegramBadRequest):
                    await call.message.edit_text(text, reply_markup=keyboard)
            elif action == "edit":
                await call.message.edit_reply_markup(reply_markup=self._fields(draft, card))
            elif action == "items":
                await call.message.edit_reply_markup(reply_markup=self._items(draft, card, index))
            elif action == "item" and index < len(card.items):
                await call.message.edit_text(item_line(index + 1, card.items[index]) + "\n\nЧто исправить?",
                                             reply_markup=_kb(
                    [("Название", f"{key}:set:name:{index}"), ("Количество", f"{key}:set:count:{index}")],
                    [("Цена", f"{key}:set:price:{index}"), ("Убрать", f"{key}:del:{index}")],
                    *([[("Прочитано верно", f"{key}:fine:{index}")]]
                      if card.items[index].doubt and card.items[index].total_tiyin else []),
                    [("Назад", f"{key}:back")]))
            elif action == "set":
                index = int(args[1]) if len(args) > 1 and args[1].isdigit() else -1
                if arg not in (EDIT_ITEM if index >= 0 else EDIT) or index >= len(card.items):
                    return
                card.waiting, card.asked_at = f"{arg}:{index}" if index >= 0 else arg, time()
                receipts.store(s, draft, card)
                head = f"{item_line(index + 1, card.items[index])}\n\n" if index >= 0 else ""
                await call.message.edit_text(head + (EDIT_ITEM if index >= 0 else EDIT)[arg],
                                             reply_markup=_kb([("Назад", f"{key}:back")]))
            elif action == "pays":
                await call.message.edit_reply_markup(reply_markup=_kb(
                    *[[(title, f"{key}:pay:{code}")] for code, title in receipts.PAYMENTS.items()],
                    [("Не знаю", f"{key}:skip:payment"), ("Назад", f"{key}:back")]))
            elif action == "cats":
                buttons = [(title, f"{key}:cat:{code}") for code, title in CATEGORIES.items()]
                await call.message.edit_reply_markup(reply_markup=_kb(
                    *[buttons[i:i + 2] for i in range(0, len(buttons), 2)], [("Назад", f"{key}:back")]))
            else:
                self._quick(card, action, args, index)
                receipts.store(s, draft, card)
                await self._redraw(call, draft, s, user)

        @router.message(Command("history"))
        async def history(message: Message, command: CommandObject, s, user):
            query = (command.args or "").strip()[:100]
            self.searches[message.from_user.id] = query
            text, keyboard = self._list(s, user, query, 0)
            await message.answer(text, reply_markup=keyboard)

        @router.callback_query(F.data.regexp(r"^h:[poref]:\d{1,9}$"))
        async def browse(call: CallbackQuery, s, user):
            await call.answer()
            _, action, number = call.data.split(":")
            if action == "p":
                text, keyboard = self._list(s, user, self.searches.get(call.from_user.id, ""), int(number))
                with suppress(TelegramBadRequest):
                    await call.message.edit_text(text, reply_markup=keyboard)
                return
            if action == "r":
                draft = receipts.get_draft(s, user, int(number))
                if draft:
                    await self.show(call.message, draft, s, user)
                else:
                    await call.message.answer("Этот чек уже обработан.")
                return
            tx = service.get_tx(s, user, int(number))
            if not tx or tx.source not in receipts.SOURCES:
                await call.message.answer("Этого чека уже нет.")
                return
            if action == "o":
                text, keyboard = self._open(s, user, tx)
                await call.message.answer(text, reply_markup=keyboard)
            elif action == "e":
                draft = receipts.new_draft(s, user, receipts.from_tx(s, user, tx), tx=tx)
                await self.show(call.message, draft, s, user)
            else:
                receipt = receipts.get_receipt(s, user, tx)
                file = photos.path(receipt.photo) if receipt else None
                if not file:
                    await call.message.answer("Фото к этому чеку нет.")
                    return
                send = (call.message.answer_photo if file.suffix in (".jpg", ".png", ".webp")
                        else call.message.answer_document)
                try:
                    await send(FSInputFile(file), caption=self._short(user, tx))
                except TelegramBadRequest:  # слишком длинная картинка для «фото»
                    await call.message.answer_document(FSInputFile(file), caption=self._short(user, tx))

    @staticmethod
    def _quick(card: Card, action: str, args: list[str], index: int) -> None:
        """Ответы кнопками, без текста."""
        arg = args[0] if args else ""
        card.waiting = ""
        if action == "pay" and arg in receipts.PAYMENTS:
            card.payment = arg
            card.settle("payment")
        elif action == "cat" and arg in CATEGORIES:
            card.category = arg
        elif action == "skip":
            what = ":".join(args)
            if what == "payment":
                card.payment = ""
            if what in receipts.missing(card):
                card.unknown.append(what)
        elif action == "rest" and index < len(card.items) and len(args) == 2:
            if args[1] == str(receipts.rest_price(card, index)) and 0 < int(args[1]) <= MAX_TIYIN:
                card.items[index].total_tiyin, card.items[index].doubt = int(args[1]), ""
        elif action == "fine" and index < len(card.items):
            card.items[index].doubt = ""
        elif action == "del" and index < len(card.items):
            del card.items[index]
            # «Цена не видна» помним по номеру строки, а номера сдвинулись
            card.unknown = [u for u in card.unknown if not u.startswith("price:")] + [
                f"price:{n - (n > index)}" for n in
                (int(u[6:]) for u in card.unknown if u.startswith("price:")) if n != index]
