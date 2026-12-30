import asyncio
from contextlib import suppress
from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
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
from app.bot.payments import HINT as PAYME_HINT
from app.bot.payments import Payments
from app.bot.receipts import Receipts
from app.bot.uzum_orders import HINT as UZUM_HINT
from app.bot.uzum_orders import UzumOrders
from app.config import settings
from app.core import insight, service
from app.core.categories import CATEGORIES, category_title, find_category
from app.core.entry import BadDate, parse_entry
from app.core.money import NO_NAME, SeveralAmounts, fmt, parse_expense
from app.core.ocr import MAX_BYTES, BadPhoto, read_photo
from app.core.orders import looks_like_screenshot
from app.core.ratelimit import RateLimit
from app.core.speech import MAX_SECONDS, BadVoice, recognize, to_entry_text
from app.core.uzum import UzumError, fetch_product, product_url

SCAN = ("Пришлите сюда фото чека: я прочитаю товары и сумму. Снимайте ровно, при хорошем свете, "
        "чек на весь кадр. Перед записью покажу всё, что прочитал. Фото сохраню вместе с чеком, "
        "оно лежит только на компьютере бота.\n\nТочнее всего так: откройте чек по QR на сайте "
        "ofd.soliq.uz, нажмите там «скачать» и пришлите мне PDF.")
COMMANDS = {
    "scan": "Сканировать чек",
    "history": "Мои чеки: список и поиск",
    "uzum": "Покупки из Uzum Market",
    "payme": "Платежи из Payme",
    "today": "Сколько можно потратить сегодня",
    "report": "Отчёт за день, неделю или месяц",
    "goal": "Цель накоплений",
    "month": "Траты по категориям за месяц",
    "waste": "Лишние траты",
    "limit": "Поставить лимит",
    "export": "Скачать данные в CSV",
    "delete": "Удалить все данные",
}
APP_HINT = "\n\nПриложение: кнопка «Расходы» слева от поля ввода."
HELP = (
    "Напишите трату одним сообщением, например:\n<code>такси 25000</code>\n"
    "<code>продукты 180 тыс</code>\n<code>вчера обед 45000</code>\n\n"
    "Или скажите голосом: «такси двадцать тысяч».\n\n"
    "Доход:\n<code>зарплата 3 млн</code>\n<code>+500000 подработка</code>\n\n"
    + "\n".join(f"/{c} — {t.lower()}" for c, t in COMMANDS.items())
)
CONSENT = (
    "Привет! Я считаю доходы и расходы и помогаю найти лишние траты.\n\n"
    "Я сохраню ваш Telegram ID, доходы и траты, которые вы запишете, и фото чеков, которые вы "
    "пришлёте. Больше ничего. Удалить всё можно командой /delete.\n\n"
    "Никогда не присылайте номер карты, PIN, CVV и коды из SMS."
)


def help_text() -> str:
    return HELP + (APP_HINT if settings.miniapp_url or settings.cloudflared or settings.tunnel_service else "")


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


def tx_keyboard(tx) -> InlineKeyboardMarkup:
    tx_id = tx.id
    if tx.direction == "income":
        return kb([("Это расход", f"f:{tx_id}"), ("Удалить", f"x:{tx_id}")])
    uzum = [[("Открыть чек", f"h:o:{tx_id}"), ("Сравнить с Uzum", f"u:{tx_id}")]] if (
        tx.source in ("receipt_photo", "receipt_qr")) else []
    return kb(
        *uzum,
        [("Нужно", f"v:{tx_id}:need"), ("Дешевле", f"v:{tx_id}:cheaper"),
         ("Зря", f"v:{tx_id}:waste")],
        [("Категория", f"c:{tx_id}")]
        + ([("Это доход", f"f:{tx_id}")] if tx.source == "manual" else [])
        + [("Удалить", f"x:{tx_id}")],
    )


def tx_text(tx) -> str:
    sign = "+" if tx.direction == "income" else ""
    text = f"<b>{escape(tx.merchant)}</b>: {sign}{fmt(tx.amount_tiyin)}\n{category_title(tx.category)}"
    text += {"uzum_market": " · Uzum", "payme": " · Payme"}.get(tx.source, "")
    return text + (f" · {service.VERDICTS[tx.verdict]}" if tx.verdict else "")


def price_text(row: dict) -> str:
    """Одна строка сравнения: товар из чека и такой же на Uzum."""
    number = f"{row['quantity']:g}".replace(".", ",")
    text = f"<b>{escape(row['name'])}</b>: {fmt(row['unit_tiyin'])}"
    if row["quantity"] != 1:
        text += f" за 1 (в чеке {number} на {fmt(row['total_tiyin'])})"
    if uzum := row["uzum"]:
        diff = uzum["cheaper_tiyin"]
        result = (f"на Uzum дешевле на {fmt(diff)}" if diff > 0 else
                  f"в магазине дешевле на {fmt(-diff)}" if diff < 0 else "цена одинаковая")
        day = f"{uzum['checked_at'][8:10]}.{uzum['checked_at'][5:7]}"
        text += (f"\n<a href=\"{escape(uzum['url'])}\">Uzum</a> {day}: "
                 f"{fmt(uzum['price_tiyin'])}, {result}")
    return text


def findings_text(report: dict) -> str:
    lines = [f"• {escape(f['text'])}" for f in report["findings"]]
    if report["saving_tiyin"]:
        lines.append(f"\nМожно сэкономить до <b>{fmt(report['saving_tiyin'])}</b>")
    return "\n".join(lines)


def month_text(report: dict) -> str:
    if not report["total_tiyin"] and not report["income_tiyin"]:
        return "В этом месяце трат пока нет.\n\n" + HELP
    period = f"{report['month']:02d}.{report['year']}"
    income = fmt(report["income_tiyin"]) if report["income_tiyin"] else "пока не записаны"
    lines = [f"Доходы: {income}",
             f"<b>Потрачено за {period}: {fmt(report['total_tiyin'])}</b>", ""]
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
    photo_limiter = RateLimit(12)
    products: dict[int, object] = {}  # товар Uzum, пока ждём, с чем его сравнить
    waiting: dict[int, str] = {}  # на что потратили, пока ждём сумму
    orders = UzumOrders()  # покупки со скриншотов Uzum
    payments = Payments()  # платежи со скриншотов Payme
    cards = Receipts(tx_keyboard)  # чеки: проверка перед записью и история
    orders.register(router)
    payments.register(router)
    cards.register(router)
    repeats: dict[str, tuple] = {}  # похожие записи, пока ждём «записать ещё раз»

    def saved_text(s, user, tx) -> str:
        text = ("Записал доход\n" if tx.direction == "income" else "Записал\n") + tx_text(tx)
        if (day := service.local_time(user, tx.happened_at)).date() != service.today(user):
            text += f"\nДата: {day:%d.%m.%Y}"
        if "big" in service.tx_flags(s, user, [tx])[tx.id]:
            text += "\n\n❗ Необычно большая трата для этой категории. Проверьте сумму."
        for item in service.limit_warnings(s, user, tx):
            text += f"\n\n⚠️ Лимит «{item['title']}»: использовано {item['percent']}%"
        if warning := insight.day_warning(s, user, [tx]):
            text += f"\n\n⚠️ {warning}"
        return text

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

    @router.message(F.text.func(product_url))
    async def uzum_link(message: Message, s, user):
        items = service.last_receipt_items(s, user)
        if not items:
            await message.answer("Сначала пришлите фото чека, потом ссылку на такой же товар.")
            return
        if not photo_limiter.allow(message.from_user.id):
            await message.answer("Слишком много запросов, подождите минуту.")
            return
        try:
            product = await fetch_product(product_url(message.text))
        except UzumError as error:
            await message.answer(str(error))
            return
        products[message.from_user.id] = product
        items = sorted(items, key=lambda i: service.similar(i.name, product.title), reverse=True)
        await message.answer(
            f"На Uzum: <b>{escape(product.title)}</b>, {fmt(product.price_tiyin)}\n\n"
            "Какой это товар из последнего чека?",
            reply_markup=kb(*[[(i.name[:60], f"p:{i.id}")] for i in items[:20]]))

    @router.callback_query(F.data.regexp(r"^p:\d+$"))
    async def uzum_match(call: CallbackQuery, s, user):
        await call.answer()
        product = products.pop(call.from_user.id, None)
        item = service.get_item(s, user, int(call.data[2:]))
        if not product or not item:
            await call.message.edit_text("Пришлите ссылку на товар ещё раз.")
            return
        service.save_uzum_price(s, user, item, product)
        row = service.compare_items(s, user, [item])[0]
        await call.message.edit_text(
            price_text(row) + "\n\nПроверьте, что вес или объём одинаковый. "
            "Доставка не учтена. В следующих чеках сравню этот товар сам.",
            disable_web_page_preview=True)

    @router.callback_query(F.data.regexp(r"^u:\d+$"))
    async def uzum_compare(call: CallbackQuery, s, user):
        await call.answer()
        tx = service.get_tx(s, user, int(call.data[2:]))
        rows = service.compare_items(
            s, user, service.items_by_tx(s, user, [tx]).get(tx.id, [])) if tx else []
        if not rows:
            await call.message.answer("В этом чеке нет товаров.")
            return
        known = [price_text(r) for r in rows if r["uzum"]]
        unknown = [r for r in rows if not r["uzum"]][:20]
        text = "\n\n".join(known[:20])
        if unknown:
            text += ("\n\n" if text else "") + (
                "Нажмите на товар, откроется поиск Uzum. Найдите такой же и пришлите мне "
                "ссылку на него: я сравню цену и запомню.")
        await call.message.answer(
            text, disable_web_page_preview=True,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=r["name"][:60], url=r["search_url"])]
                for r in unknown]) if unknown else None)

    @router.message(Command("scan"))
    @router.message(F.text.contains("://"))  # в ссылке есть цифры, но это не сумма
    async def scan(message: Message):
        await message.answer(SCAN)

    @router.message(Command("uzum"))
    async def uzum(message: Message):
        await message.answer(UZUM_HINT)

    @router.message(Command("month"))
    async def month(message: Message, s, user):
        report = service.month_report(s, user, *service.current_month(user))
        await message.answer(month_text(report), reply_markup=app_button())

    @router.message(Command("payme"))
    async def payme(message: Message):
        await message.answer(PAYME_HINT)

    @router.message(Command("today"))
    async def today(message: Message, s, user):
        budget = insight.daily_budget(s, user)
        await message.answer(insight.budget_text(budget) if budget else
                             "Сначала поставьте лимит на месяц, например: <code>/limit 3000000</code>. "
                             "Я разделю остаток на оставшиеся дни.")

    def report_keyboard(period: str, offset: int) -> InlineKeyboardMarkup:
        kinds = [(("• " if p == period else "") + title, f"rep:{p}:0") for p, title in
                 (("day", "День"), ("week", "Неделя"), ("month", "Месяц"))]
        steps = [("‹ Раньше", f"rep:{period}:{offset - 1}")]
        if offset < 0:
            steps.append(("Позже ›", f"rep:{period}:{offset + 1}"))
        return kb(kinds, steps)

    @router.message(Command("report"))
    async def report(message: Message, s, user):
        await message.answer(insight.report_text(insight.period_report(s, user, "week")),
                             reply_markup=report_keyboard("week", 0))

    @router.callback_query(F.data.regexp(r"^rep:(day|week|month):(0|-\d{1,3})$"))
    async def show_report(call: CallbackQuery, s, user):
        await call.answer()
        _, period, offset = call.data.split(":")
        offset = max(-400, int(offset))
        text = insight.report_text(insight.period_report(s, user, period, offset))
        with suppress(TelegramBadRequest):  # нажали тот же отчёт, ничего не изменилось
            await call.message.edit_text(text, reply_markup=report_keyboard(period, offset))

    @router.message(Command("goal"))
    async def goal(message: Message, command: CommandObject, s, user):
        how = ("Поставить цель: <code>/goal ноутбук 5000000</code>\nУбрать: <code>/goal 0</code>")
        args = (command.args or "").strip()
        old = insight.goal_status(s, user)
        if not args:
            await message.answer((escape(insight.goal_text(old)) + "\n\n" if old else "") + how)
            return
        if args == "0":
            insight.set_goal(s, user, "", 0)
            await message.answer("Цель убрана." if old else "Цели и не было.")
            return
        try:
            parsed = parse_expense(args)
        except SeveralAmounts:
            parsed = None
        if not parsed:
            await message.answer("Не понял сумму. " + how)
            return
        title = "Накопить" if parsed[0] == NO_NAME else parsed[0][:100]
        insight.set_goal(s, user, title, parsed[1])
        await message.answer(escape(insight.goal_text(insight.goal_status(s, user))))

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
        await message.answer("Удалить все ваши траты, чеки с фото, лимиты и настройки? Вернуть их не получится.\n\n"
                             f"Из ежедневных копий базы они исчезнут через {settings.copies_keep} дней.",
                             reply_markup=kb([("Да, удалить", "del:yes"), ("Нет", "del:no")]))

    @router.callback_query(F.data.startswith("del:"))
    async def do_delete(call: CallbackQuery, s, user):
        await call.answer()
        if call.data == "del:yes":
            service.delete_user(s, user)
            waiting.pop(call.from_user.id, None)
            cards.forget(call.from_user.id)
            orders.forget(call.from_user.id)
            payments.forget(call.from_user.id)
            for key in [k for k, v in repeats.items() if v[0] == call.from_user.id]:
                del repeats[key]
            products.pop(call.from_user.id, None)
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
        for number, line in enumerate(lines):
            try:
                parsed = parse_entry(line, user.timezone)
            except BadDate:
                await message.answer(f"Такой даты нет или она ещё не наступила: «{escape(line[:100])}»")
                continue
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
            if parsed.merchant == NO_NAME and name:
                parsed.merchant, name = name, None
            if old := service.find_repeat(s, user, parsed.merchant, parsed.amount_tiyin,
                                          parsed.happened_at, parsed.direction):
                key = f"{message.from_user.id}_{message.message_id}_{number}"
                if len(repeats) >= 1000:
                    repeats.pop(next(iter(repeats)))
                repeats[key] = (message.from_user.id, parsed, "Не записал: она уже есть.")
                await message.answer(escape(service.repeat_text(user, old)) + " Записать ещё раз?",
                                     reply_markup=kb([("Да, ещё одна", f"d:{key}:yes"),
                                                      ("Нет, это она же", f"d:{key}:no")]))
                continue
            tx = service.add_expense(s, user, parsed.merchant, parsed.amount_tiyin,
                                     happened_at=parsed.happened_at, direction=parsed.direction)
            await message.answer(saved_text(s, user, tx), reply_markup=tx_keyboard(tx))

    @router.callback_query(F.data.regexp(r"^d:\w+:(yes|no)$"))
    async def repeat(call: CallbackQuery, s, user):
        await call.answer()
        _, key, answer = call.data.split(":")
        owner, entry, refusal = repeats.get(key, (None, None, ""))
        if owner != call.from_user.id:
            await call.message.edit_text("Этот вопрос устарел. Напишите запись ещё раз.")
            return
        del repeats[key]
        if answer == "no":
            await call.message.edit_text(refusal)
            return
        tx = service.add_expense(s, user, entry.merchant, entry.amount_tiyin,
                                 happened_at=entry.happened_at, direction=entry.direction)
        await call.message.edit_text(saved_text(s, user, tx), reply_markup=tx_keyboard(tx))

    @router.message(F.voice)
    async def voice(message: Message, s, user):
        """Голос может ослышаться, поэтому без «Записать» ничего не сохраняем."""
        if not photo_limiter.allow(message.from_user.id):
            await message.answer("Слишком много записей, подождите минуту.")
            return
        if message.voice.duration > MAX_SECONDS or (message.voice.file_size or 0) > MAX_BYTES:
            await message.answer(f"Говорите короче, до {MAX_SECONDS} секунд: одна трата, одна запись.")
            return
        data = (await message.bot.download(message.voice)).read()
        try:
            heard = await asyncio.to_thread(recognize, data)
        except BadVoice as error:
            await message.answer(str(error))
            return
        again = "Скажите ещё раз, например «такси двадцать тысяч», или напишите текстом."
        if not heard:
            await message.answer("Не расслышал. " + again)
            return
        head = f"Услышал: «{escape(heard[:300])}»\n\n"
        try:
            entry = parse_entry(to_entry_text(heard), user.timezone)
        except SeveralAmounts:
            await message.answer(head + "Здесь несколько сумм. Скажите каждую трату отдельно.")
            return
        except BadDate:
            entry = None
        if not entry or entry.amount_tiyin < 1000 * 100:  # «такси двадцать»: сум или тысяч?
            await message.answer(head + "Не понял сумму. " + again)
            return
        day = service.local_time(user, entry.happened_at).date() if entry.happened_at else service.today(user)
        kind = "Доход" if entry.direction == "income" else "Расход"
        text = f"{head}<b>{kind}: {escape(entry.merchant)}, {fmt(entry.amount_tiyin)}</b>\nДата: {day:%d.%m.%Y}"
        if old := service.find_repeat(s, user, entry.merchant, entry.amount_tiyin,
                                      entry.happened_at, entry.direction):
            text += "\n\n⚠️ " + escape(service.repeat_text(user, old))
        key = f"{message.from_user.id}_{message.message_id}_v"
        if len(repeats) >= 1000:
            repeats.pop(next(iter(repeats)))
        repeats[key] = (message.from_user.id, entry, "Не записал. " + again)
        await message.answer(text + "\n\nВсё верно?", reply_markup=kb(
            [("Записать", f"d:{key}:yes"), ("Нет", f"d:{key}:no")]))

    @router.message(F.photo | F.document.mime_type.startswith("image/")
                    | (F.document.mime_type == "application/pdf"))
    async def receipt(message: Message, s, user):
        if not photo_limiter.allow(message.from_user.id):
            await message.answer("Не больше 12 фото в минуту, подождите немного.")
            return
        file = message.photo[-1] if message.photo else message.document
        if (file.file_size or 0) > MAX_BYTES:
            await message.answer("Фото больше 10 МБ")
            return
        await message.answer("Читаю, это займёт до минуты…")
        data = (await message.bot.download(file)).read()
        try:
            if await orders.take(message, data, s, user, "uzum" in (message.caption or "").lower()):
                return
            if looks_like_screenshot(data) and await payments.take(message, data, s, user):
                return
            photo = await asyncio.to_thread(read_photo, data)
        except BadPhoto as error:
            await message.answer(str(error))
            return
        if await orders.take_receipt(message, photo, s, user):
            return
        if not photo.items and not photo.total_tiyin and not photo.qr:
            await message.answer("Не разобрал чек. Снимите его ровно, при хорошем свете, чтобы он занимал "
                                 "весь кадр, или напишите: <code>продукты 87500</code>")
            return
        await cards.take(message, photo, data, s, user)

    @router.callback_query(F.data.regexp(r"^r:\d+$"))
    async def old_receipt(call: CallbackQuery):
        """Кнопки под чеками, прочитанными до обновления."""
        await call.answer()
        await call.message.edit_text("Этот чек устарел и не записан. Пришлите фото ещё раз.")

    @router.message()
    async def other(message: Message):
        await message.answer("Это пока не читаю. Пришлите фото чека, голосовое или напишите текстом: "
                             "<code>такси 25000</code>")

    @router.callback_query(F.data.regexp(r"^[vcxsykfg]:\d+(:\w+)?$"))
    async def edit(call: CallbackQuery, s, user):
        action, tx_id, *rest = call.data.split(":")
        value = rest[0] if rest else ""
        tx = service.get_tx(s, user, int(tx_id))
        if not tx:
            await call.answer("Эта запись уже удалена")
            return
        await call.answer()
        if action == "x":
            await call.message.edit_text(
                f"Удалить эту запись?\n{tx_text(tx)}",
                reply_markup=kb([("Да, удалить", f"y:{tx.id}"), ("Нет", f"k:{tx.id}")]))
        elif action == "k":
            await call.message.edit_text(tx_text(tx), reply_markup=tx_keyboard(tx))
        elif action == "f":
            other = "расход" if tx.direction == "income" else "доход"
            await call.message.edit_text(
                f"Сделать эту запись: {other}?\n{tx_text(tx)}",
                reply_markup=kb([("Да", f"g:{tx.id}:{other == 'доход' and 'income' or 'expense'}"),
                                 ("Нет", f"k:{tx.id}")]))
        elif action == "g":
            if value not in ("income", "expense") or tx.source != "manual":
                return
            service.set_direction(s, user, tx, value)
            await call.message.edit_text(tx_text(tx), reply_markup=tx_keyboard(tx))
        elif action == "y":
            text = f"Удалено: {tx_text(tx)}"
            service.delete_tx(s, tx)
            await call.message.edit_text(text)
        elif tx.direction == "income":
            return  # старая кнопка: у дохода нет категории и оценки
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
            await call.message.edit_text(tx_text(tx), reply_markup=tx_keyboard(tx))

    return router
