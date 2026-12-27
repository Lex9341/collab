import asyncio
from html import escape

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    WebAppInfo,
)

from app.bot.menu import set_button
from app.config import settings
from app.core import service
from app.core.categories import CATEGORIES, find_category
from app.core.money import NO_NAME, SeveralAmounts, fmt, parse_expense
from app.core.ocr import MAX_BYTES, BadPhoto, read_photo
from app.core.ratelimit import RateLimit

SCAN = ("Пришлите сюда фото чека: я прочитаю товары и сумму. Снимайте ровно, при хорошем свете, "
        "чек на весь кадр. Фото я не сохраняю.")
COMMANDS = {
    "scan": "Сканировать чек",
    "month": "Отчёт за месяц",
    "waste": "Лишние траты",
    "limit": "Поставить лимит",
    "export": "Скачать данные в CSV",
    "delete": "Удалить все данные",
}
APP_HINT = "\n\nПриложение: кнопка «Расходы» слева от поля ввода."
HELP = (
    "Напишите трату одним сообщением, например:\n<code>такси 25000</code>\n"
    "<code>продукты 180 тыс</code>\n\n"
    + "\n".join(f"/{c} — {t.lower()}" for c, t in COMMANDS.items())
)
CONSENT = (
    "Привет! Я считаю расходы и помогаю найти лишние траты.\n\n"
    "Я сохраню ваш Telegram ID и траты, которые вы запишете. Больше ничего. "
    "Удалить всё можно командой /delete.\n\n"
    "Никогда не присылайте номер карты, PIN, CVV и коды из SMS."
)


def help_text() -> str:
    return HELP + (APP_HINT if settings.miniapp_url or settings.cloudflared else "")


def kb(*rows: list[tuple[str, str]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=t, callback_data=d) for t, d in row] for row in rows
    ])


def app_button() -> InlineKeyboardMarkup | None:
    if not settings.miniapp_url.startswith("https://"):
        return None
    button = InlineKeyboardButton(text="Открыть приложение",
                                  web_app=WebAppInfo(url=settings.miniapp_url))
    return InlineKeyboardMarkup(inline_keyboard=[[button]])


def tx_keyboard(tx_id: int) -> InlineKeyboardMarkup:
    return kb(
        [("Нужно", f"v:{tx_id}:need"), ("Дешевле", f"v:{tx_id}:cheaper"),
         ("Зря", f"v:{tx_id}:waste")],
        [("Категория", f"c:{tx_id}"), ("Отменить", f"x:{tx_id}")],
    )


def tx_text(tx) -> str:
    text = f"<b>{escape(tx.merchant)}</b>: {fmt(tx.amount_tiyin)}\n{CATEGORIES[tx.category]}"
    return text + (f" · {service.VERDICTS[tx.verdict]}" if tx.verdict else "")


def findings_text(report: dict) -> str:
    lines = [f"• {escape(f['text'])}" for f in report["findings"]]
    if report["saving_tiyin"]:
        lines.append(f"\nМожно сэкономить до <b>{fmt(report['saving_tiyin'])}</b>")
    return "\n".join(lines)


def month_text(report: dict) -> str:
    if not report["total_tiyin"]:
        return "В этом месяце трат пока нет.\n\n" + HELP
    period = f"{report['month']:02d}.{report['year']}"
    lines = [f"<b>Потрачено за {period}: {fmt(report['total_tiyin'])}</b>", ""]
    for c in report["categories"]:
        percent = c["amount_tiyin"] * 100 // report["total_tiyin"]
        lines.append(f"{c['title']}: {fmt(c['amount_tiyin'])} ({percent}%)")
    lines += ["", f"Отмечено «зря»: {fmt(report['waste_tiyin'])}"]
    lines += [f"Лимит «{x['title']}»: {x['percent']}%" for x in report["limits"]]
    if report["findings"]:
        lines += ["", findings_text(report)]
    if not report["enough_history"]:
        lines += ["", "Сравнение с обычными тратами появится после 3 месяцев."]
    return "\n".join(lines)


def make_router(sessions) -> Router:
    router = Router()
    limiter = RateLimit(settings.requests_per_minute)
    photo_limiter = RateLimit(6)
    drafts: dict[int, object] = {}  # прочитанный чек, пока ждём подтверждения
    waiting: dict[int, str] = {}  # на что потратили, пока ждём сумму

    @router.message.outer_middleware()
    @router.callback_query.outer_middleware()
    async def with_session(handler, event, data):
        sender = event.from_user
        if not sender or not limiter.allow(sender.id):
            return None
        if isinstance(event, Message) and event.chat.type != "private":
            return None  # в группе траты увидели бы все
        with sessions() as s:
            user = service.get_user(s, sender.id)
            data.update(s=s, user=user)
            allowed = user and user.consent_at
            if not allowed and getattr(event, "data", None) != "consent":
                if isinstance(event, CallbackQuery):
                    await event.answer("Сначала нажмите /start")
                else:
                    await event.answer(CONSENT, reply_markup=kb([("Согласен", "consent")]))
                return None
            return await handler(event, data)

    @router.callback_query(F.data == "consent")
    async def consent(call: CallbackQuery, s):
        service.give_consent(s, call.from_user.id)
        await call.answer()
        await set_button(call.bot, call.from_user.id)
        await call.message.answer("Готово! " + help_text(), reply_markup=app_button())

    @router.message(CommandStart())
    @router.message(Command("help"))
    async def start(message: Message):
        await message.answer(help_text(), reply_markup=app_button())

    @router.message(Command("scan"))
    @router.message(F.text.contains("://"))  # в ссылке есть цифры, но это не сумма
    async def scan(message: Message):
        await message.answer(SCAN)

    @router.message(Command("month"))
    async def month(message: Message, s, user):
        report = service.month_report(s, user, *service.current_month(user))
        await message.answer(month_text(report), reply_markup=app_button())

    @router.message(Command("waste"))
    async def waste(message: Message, s, user):
        report = service.month_report(s, user, *service.current_month(user))
        await message.answer(findings_text(report) or "Лишних трат в этом месяце не нашёл.")

    @router.message(Command("limit"))
    async def limit(message: Message, command: CommandObject, s, user):
        try:
            parsed = parse_expense(command.args or "")
        except SeveralAmounts:
            parsed = None
        name = parsed[0] if parsed else ""
        category = "total" if name == NO_NAME else find_category(name)
        if not parsed or not category:
            await message.answer(
                "На весь месяц: <code>/limit 3000000</code>\n"
                "На категорию: <code>/limit кафе 500000</code>\n\n"
                "Категории: " + ", ".join(CATEGORIES.values()))
            return
        service.set_limit(s, user, category, parsed[1])
        title = CATEGORIES.get(category, "Весь месяц")
        await message.answer(f"Лимит «{title}»: {fmt(parsed[1])}. Предупрежу на 80% и 100%.")

    @router.message(Command("export"))
    async def export(message: Message, s, user):
        file = BufferedInputFile(service.export_csv(s, user), "rashody.csv")
        await message.answer_document(file)

    @router.message(Command("delete"))
    async def ask_delete(message: Message):
        await message.answer("Удалить все ваши траты, лимиты и настройки? Вернуть их не получится.",
                             reply_markup=kb([("Да, удалить", "del:yes"), ("Нет", "del:no")]))

    @router.callback_query(F.data.startswith("del:"))
    async def do_delete(call: CallbackQuery, s, user):
        await call.answer()
        if call.data == "del:yes":
            service.delete_user(s, user)
            waiting.pop(call.from_user.id, None)
            drafts.pop(call.from_user.id, None)
            await call.message.edit_text("Все ваши данные удалены. Начать заново: /start")
        else:
            await call.message.edit_text("Ничего не удалено.")

    @router.message(F.text.startswith("/"))
    async def unknown(message: Message):
        await message.answer(help_text())

    @router.message(F.text)
    async def expense(message: Message, s, user):
        lines = [line for line in message.text.splitlines() if line.strip()][:20]
        name = waiting.pop(message.from_user.id, None)
        for line in lines:
            try:
                parsed = parse_expense(line)
            except SeveralAmounts:
                await message.answer(f"Вижу несколько сумм: «{escape(line[:100])}». "
                                     "Напишите каждую трату с новой строки.")
                continue
            if not parsed:
                if len(lines) == 1 and not any(c.isdigit() for c in line):
                    waiting[message.from_user.id] = line.strip()[:200]
                    await message.answer(f"Сколько потратили на «{escape(line.strip()[:100])}»? "
                                         "Отправьте сумму, например <code>25000</code>")
                else:
                    await message.answer(f"Не понял сумму: «{escape(line[:100])}». "
                                         "Напишите так: <code>такси 25000</code>")
                continue
            merchant, amount = parsed
            if merchant == NO_NAME and name:
                merchant, name = name, None
            tx = service.add_expense(s, user, merchant, amount)
            text = "Записал\n" + tx_text(tx)
            for item in service.limit_warnings(s, user, tx):
                text += f"\n\n⚠️ Лимит «{item['title']}»: использовано {item['percent']}%"
            await message.answer(text, reply_markup=tx_keyboard(tx.id))

    @router.message(F.photo | F.document.mime_type.startswith("image/"))
    async def receipt(message: Message, s, user):
        if not photo_limiter.allow(message.from_user.id):
            await message.answer("Не больше 6 фото в минуту, подождите немного.")
            return
        file = message.photo[-1] if message.photo else message.document
        if (file.file_size or 0) > MAX_BYTES:
            await message.answer("Фото больше 10 МБ")
            return
        await message.answer("Читаю чек…")
        data = await message.bot.download(file)
        try:
            photo = await asyncio.to_thread(read_photo, data.read())
        except BadPhoto as error:
            await message.answer(str(error))
            return
        if photo.qr and service.find_receipt(s, user, photo.qr):
            await message.answer("Этот чек уже добавлен")
            return
        lines = [f"• {escape(name)}: {fmt(amount)}" for name, amount in photo.items[:30]]
        if not photo.total_tiyin:
            await message.answer("\n".join(["Не нашёл итог чека.", *lines, "",
                                 "Снимите ровнее и ближе или напишите: <code>продукты 87500</code>"]))
            return
        drafts[message.from_user.id] = (message.message_id, photo)
        check = ("Сумма товаров сошлась с итогом." if photo.matches else
                 "⚠️ Товары не сошлись с итогом: часть строк прочитана неточно. Проверьте сумму.")
        await message.answer(
            "\n".join([f"<b>{escape(photo.shop or 'Чек')}: {fmt(photo.total_tiyin)}</b>", *lines, "",
                       check]),
            reply_markup=kb([("Записать", f"r:{message.message_id}"), ("Не надо", "r:0")]))

    @router.callback_query(F.data.regexp(r"^r:\d+$"))
    async def save_receipt(call: CallbackQuery, s, user):
        await call.answer()
        number, photo = drafts.get(call.from_user.id, (None, None))
        if call.data == "r:0":
            drafts.pop(call.from_user.id, None)
            await call.message.edit_text("Чек не записан.")
            return
        if call.data != f"r:{number}":
            await call.message.edit_text("Этот чек уже обработан. Пришлите фото ещё раз.")
            return
        drafts.pop(call.from_user.id)
        try:
            tx = service.add_expense(s, user, photo.shop or "Чек", photo.total_tiyin, None,
                                     photo.qr, photo.items, photo.happened_at)
        except service.DuplicateReceipt:
            await call.message.edit_text("Этот чек уже добавлен")
            return
        text = f"Записал, товаров: {len(photo.items)}\n" + tx_text(tx)
        await call.message.edit_text(text, reply_markup=tx_keyboard(tx.id))

    @router.message()
    async def other(message: Message):
        await message.answer("Это пока не читаю. Пришлите фото чека или напишите текстом: "
                             "<code>такси 25000</code>")

    @router.callback_query(F.data.regexp(r"^[vcxs]:\d+(:\w+)?$"))
    async def edit(call: CallbackQuery, s, user):
        action, tx_id, *rest = call.data.split(":")
        value = rest[0] if rest else ""
        tx = service.get_tx(s, user, int(tx_id))
        if not tx:
            await call.answer("Эта запись уже удалена")
            return
        await call.answer()
        if action == "x":
            text = f"Отменено: {tx_text(tx)}"
            s.delete(tx)
            s.commit()
            await call.message.edit_text(text)
        elif action == "c":
            buttons = [(title, f"s:{tx.id}:{code}") for code, title in CATEGORIES.items()]
            rows = [buttons[i : i + 3] for i in range(0, len(buttons), 3)]
            await call.message.edit_reply_markup(reply_markup=kb(*rows))
        else:
            if action == "v" and value in service.VERDICTS and tx.verdict != value:
                tx.verdict = value
                s.commit()
            elif action == "s" and value in CATEGORIES:
                service.set_category(s, user, tx, value)
            else:
                return  # ничего не изменилось, Telegram отклонит такую правку
            await call.message.edit_text(tx_text(tx), reply_markup=tx_keyboard(tx.id))

    return router
