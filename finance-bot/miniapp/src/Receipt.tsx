import { type FormEvent, useEffect, useRef, useState } from "react";
import { api, ApiError, ask, groupDigits, type Item, loadPhoto, money, type Month, type Receipt, type ReceiptItem, shrink, tg, toTiyin, type Tx } from "./api";
import { Icon, Row } from "./ui";

const PAYMENTS = { card: "Карта", cash: "Наличные", mixed: "Карта и наличные" };
const DOUBTS: Record<string, string> = {
  price: "Цена прочиталась неуверенно, сравните с чеком",
  quantity: "Количество или вес не разобрал, проверьте",
  computed: "Цены на чеке не видно, она вычислена по итогу. Проверьте",
};
type Line = ReceiptItem & { key: number };
let lastKey = 0;
const lines = (items: ReceiptItem[]): Line[] => items.map((i) => ({ ...i, key: ++lastKey }));

/** Время в чеках ташкентское, где бы ни был телефон. */
const local = (iso: string | null) => (iso ? new Date(Date.parse(iso) + 5 * 3600000).toISOString() : "");
const showDay = (iso: string) => local(iso).slice(0, 10).split("-").reverse().join(".");
const number = (q: number) => q.toLocaleString("ru-RU", { maximumFractionDigits: 4 });

/** Товары с учётом скидки минус итог. Скидка бывает уже вычтена из цен. Так же считает сервер. */
function difference(items: ReceiptItem[], discount: number, total: number) {
  if (!items.length || !total) return 0;
  const goods = items.reduce((sum, i) => sum + i.total_tiyin, 0);
  const inside = items.reduce((sum, i) => sum + i.discount_tiyin, 0);
  return goods === total ? 0 : goods - Math.max(0, discount - inside) - total;
}

function MoneyInput({ value, onChange, label }: { value: number; onChange: (tiyin: number) => void; label: string }) {
  return (
    <input inputMode="numeric" placeholder="Сумма, сум" aria-label={label}
      value={value ? groupDigits(String(Math.round(value / 100))) : ""}
      onChange={(e) => onChange(toTiyin(groupDigits(e.target.value)))} />
  );
}

export function ReceiptSheet({ data, receipt: first, onClose, onChanged }: {
  data: Month;
  receipt: Receipt;
  onClose: () => void;
  /** Чек записан, изменён или удалён: пора обновить данные. */
  onChanged: () => Promise<void>;
}) {
  const [receipt, setReceipt] = useState(first);
  const [items, setItems] = useState(() => lines(first.items));
  const [open, setOpen] = useState(0);
  const [doubts, setDoubts] = useState(first.doubts);
  const [day, setDay] = useState(local(first.happened_at).slice(0, 10));
  const [time, setTime] = useState(first.timed ? local(first.happened_at).slice(11, 16) : "");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [question, setQuestion] = useState("");
  const [done, setDone] = useState("");
  const [touched, setTouched] = useState(false);
  const top = useRef<HTMLFormElement>(null);
  const saved = receipt.id !== undefined;

  const set = (patch: Partial<Receipt>, sure?: string) => {
    setReceipt((r) => ({ ...r, ...patch }));
    setDoubts((all) => all.filter((d) => d !== sure));
    setTouched(true);
  };
  const change = (key: number, patch: Partial<ReceiptItem>) => {
    setItems((all) => all.map((i) => (i.key === key ? { ...i, ...patch } : i)));
    setTouched(true);
  };
  const say = (text: string, put: (text: string) => void) => {
    put(text);
    top.current?.scrollTo({ top: 0 });
  };

  const gap = difference(items, receipt.discount_tiyin, receipt.total_tiyin);
  const goods = items.reduce((sum, i) => sum + i.total_tiyin, 0);
  const priced = items.length > 0 && items.every((i) => i.total_tiyin);
  const today = local(new Date().toISOString()).slice(0, 10);
  const mark = (name: string) => doubts.includes(name) && <small className="flag">Прочитал неуверенно, сравните с чеком</small>;

  const loadFile = async (file: File) => {
    setBusy("Читаю…");
    setError("");
    try {
      const read = await api<Receipt>("POST", "/receipts/photo", await shrink(file));
      if (receipt.number && read.number && read.number !== receipt.number) {
        if (read.draft) await api("DELETE", `/receipts/drafts/${read.draft}`);
        throw new ApiError(0, `Это другой чек: №${read.number}, а вы сканировали №${receipt.number}.`);
      }
      setReceipt({ ...read, qr: receipt.qr ?? read.qr, url: receipt.url ?? read.url, number: receipt.number ?? read.number });
      setItems(lines(read.items));
      setDoubts(read.doubts);
      if (read.happened_at) {
        setDay(local(read.happened_at).slice(0, 10));
        setTime(read.timed ? local(read.happened_at).slice(11, 16) : "");
      }
    } catch (e) {
      const { message, same } = e as ApiError;
      if (same?.draft) await api("DELETE", `/receipts/drafts/${same.draft}`).catch(() => {});
      say(message, setError);
    } finally {
      setBusy("");
    }
  };

  const send = async (accept: boolean) => {
    setBusy("Сохраняю…");
    setError("");
    setQuestion("");
    const was = local(receipt.happened_at);
    // Время не меняли: оставляем как на чеке, вместе с секундами
    const same = receipt.happened_at && was.slice(0, 10) === day && (receipt.timed ? was.slice(11, 16) : "") === time;
    const body = {
      shop: receipt.shop.trim(), total_tiyin: receipt.total_tiyin, discount_tiyin: receipt.discount_tiyin,
      payment: receipt.payment, category: receipt.category, qr: receipt.qr, draft: receipt.draft ?? null,
      happened_at: same ? receipt.happened_at : `${day}T${time || "12:00"}:00+05:00`, timed: !!time, doubts, accept,
      items: items.map(({ key: _, ...i }) => ({ ...i, name: i.name.trim() })),
    };
    try {
      const result = await api<{ text: string }>(saved ? "PUT" : "POST", saved ? `/receipts/${receipt.id}` : "/receipts", body);
      await onChanged();
      say(result.text, setDone);
    } catch (e) {
      const { status, message } = e as ApiError;
      say(message, status === 428 ? setQuestion : setError);
    } finally {
      setBusy("");
    }
  };
  const submit = (e: FormEvent) => {
    e.preventDefault();
    void send(false);
  };
  const cancel = async () => {
    if (receipt.draft && !(await ask("Не сохранять этот чек? Прочитанное и фото удалятся."))) return;
    if (receipt.draft) await api("DELETE", `/receipts/drafts/${receipt.draft}`).catch(() => undefined);
    await onChanged();
    onClose();
  };
  const remove = async () => {
    if (!(await ask(`Удалить чек «${receipt.shop || "без названия"}», ${money(receipt.total_tiyin)}, вместе с фото?`))) return;
    try {
      await api("DELETE", `/transactions/${receipt.id}`);
      await onChanged();
      onClose();
    } catch (e) {
      say((e as ApiError).message, setError);
    }
  };

  if (done)
    return (
      <div className="overlay">
        <div className="sheet done" role="dialog" aria-label={done.split("\n")[0]}>
          <span className="badge"><Icon name="check" /></span>
          {done.split("\n").map((line, i) => (i ? <p key={line}>{line}</p> : <h2 key={line}>{line}</h2>))}
          <button className="primary" autoFocus onClick={onClose}>Готово</button>
        </div>
      </div>
    );

  return (
    <div className="overlay">
      <form ref={top} className="sheet" role="dialog" aria-label={saved ? "Чек" : "Проверьте чек"} onSubmit={submit}>
        <h2>{saved ? "Чек" : "Проверьте чек"}</h2>
        {error && <p className="error" role="alert">{error}</p>}
        {question && (
          <div className="tip ask" role="alertdialog" aria-label="Подтвердите">
            <p>{question}</p>
            <div className="pair">
              <button type="button" onClick={() => setQuestion("")}>Вернуться</button>
              <button type="button" className="primary" disabled={!!busy} onClick={() => void send(true)}>{saved ? "Да, изменить" : "Да, сохранить"}</button>
            </div>
          </div>
        )}
        {receipt.number && <p className="hint">Чек №{receipt.number}</p>}
        {(receipt.photo || receipt.draft) && <Picture key={receipt.draft} path={saved ? `/receipts/${receipt.id}/photo` : `/receipts/drafts/${receipt.draft}/photo`} />}
        {saved && !receipt.photo && <p className="hint">Фото к этому чеку нет. Чтобы добавить, отправьте его боту в чат.</p>}
        {!items.length && receipt.url && !receipt.draft && !saved && (
          <div className="tip steps">
            <p>В самом QR нет суммы и товаров. Чтобы они заполнились сами:</p>
            <ol>
              <li>Откройте чек и нажмите вверху значок «скачать».</li>
              <li>Вернитесь сюда и выберите скачанный PDF.</li>
            </ol>
            <div className="pair">
              <button type="button" onClick={() => tg?.openLink(receipt.url!)}>1. Открыть чек</button>
              <label className="photo second" aria-disabled={!!busy}>
                <span>{busy || "2. Выбрать PDF"}</span>
                <input type="file" accept="application/pdf,image/*" disabled={!!busy} onChange={(e) => {
                  const picked = e.target.files?.[0];
                  e.target.value = "";
                  if (picked) void loadFile(picked);
                }} />
              </label>
            </div>
            <p className="hint">Или просто введите сумму ниже.</p>
          </div>
        )}
        <label className="field">Магазин
          <input placeholder="Не видно, напишите" maxLength={200} value={receipt.shop} onChange={(e) => set({ shop: e.target.value }, "shop")} />
          {mark("shop")}
        </label>
        <div className="pair">
          <label className="field">Дата
            <input type="date" required max={today} value={day} onChange={(e) => { setDay(e.target.value); set({}, "day"); }} />
          </label>
          <label className="field">Время
            <input type="time" value={time} onChange={(e) => { setTime(e.target.value); set({}, "day"); }} />
          </label>
        </div>
        {!day ? <small className="flag">Даты на чеке не видно, укажите её</small> : mark("day") || (!time && <small className="hint">Времени на чеке не видно, можно указать</small>)}

        <h2>Товары{items.length > 0 && `: ${items.length}`}</h2>
        {!items.length && <p className="hint">Товаров не видно. Можно добавить их вручную.</p>}
        <ul className="goods">
          {items.map((i, n) => (
            <li key={i.key}>
              <button type="button" className="item" aria-expanded={open === i.key} onClick={() => setOpen(open === i.key ? 0 : i.key)}>
                <Row left={`${n + 1}. ${i.name || "Без названия"}`} right={i.total_tiyin ? money(i.total_tiyin) : "?"} />
                <small>
                  {i.quantity !== 1 && `${number(i.quantity)} × ${money(Math.round((i.total_tiyin + i.discount_tiyin) / i.quantity))}`}
                  {i.discount_tiyin > 0 && ` скидка ${money(i.discount_tiyin)}`}
                </small>
                {!i.total_tiyin ? <small className="flag">Не вижу цену, введите её</small> : i.doubt && <small className="flag">{DOUBTS[i.doubt]}</small>}
              </button>
              {open === i.key && (
                <div className="edit">
                  <label className="field">Название<input maxLength={200} value={i.name} onChange={(e) => change(i.key, { name: e.target.value })} /></label>
                  <div className="pair">
                    <label className="field">Количество или вес<Quantity value={i.quantity} onChange={(quantity) => change(i.key, { quantity, doubt: i.doubt === "quantity" ? "" : i.doubt })} /></label>
                    <label className="field">Сумма за всё<MoneyInput label="Сумма за всё количество" value={i.total_tiyin} onChange={(total_tiyin) => change(i.key, { total_tiyin, discount_tiyin: 0, doubt: i.doubt === "quantity" ? i.doubt : "" })} /></label>
                  </div>
                  <div className="pair">
                    <button type="button" className="danger" onClick={() => { setItems(items.filter((x) => x.key !== i.key)); setTouched(true); }}>Убрать</button>
                    <button type="button" onClick={() => { if (i.doubt && i.total_tiyin) change(i.key, { doubt: "" }); setOpen(0); }}>{i.doubt && i.total_tiyin ? "Верно" : "Готово"}</button>
                  </div>
                </div>
              )}
            </li>
          ))}
        </ul>
        {items.length < 100 && (
          <button type="button" className="link flat" onClick={() => {
            const [line] = lines([{ name: "", total_tiyin: 0, quantity: 1, discount_tiyin: 0, doubt: "" }]);
            setItems([...items, line]);
            setOpen(line.key);
            setTouched(true);
          }}>+ Добавить товар</button>
        )}

        <div className="pair">
          <label className="field">Скидка<MoneyInput label="Скидка" value={receipt.discount_tiyin} onChange={(discount_tiyin) => set({ discount_tiyin }, "discount")} /></label>
          <label className="field">Итог<MoneyInput label="Итог" value={receipt.total_tiyin} onChange={(total_tiyin) => set({ total_tiyin }, "total")} /></label>
        </div>
        {mark("discount") || mark("total")}
        {!receipt.total_tiyin && <small className="flag">Итога не видно, введите его</small>}
        {priced && receipt.total_tiyin > 0 && (
          <p className={gap ? "error" : "good"} role="status">
            {gap ? `Не сходится: товаров на ${money(goods)}${receipt.discount_tiyin ? `, скидка ${money(receipt.discount_tiyin)}` : ""}, итог ${money(receipt.total_tiyin)}. Разница ${money(Math.abs(gap))}.` : "Сумма товаров сошлась с итогом."}
          </p>
        )}
        <label className="field">Способ оплаты
          <select value={receipt.payment} onChange={(e) => set({ payment: e.target.value as Receipt["payment"] })}>
            <option value="">Не указан</option>
            {Object.entries(PAYMENTS).map(([code, title]) => <option key={code} value={code}>{title}</option>)}
          </select>
          {!receipt.payment && !saved && <small className="flag">На чеке не видно, выберите</small>}
        </label>
        <label className="field">Категория
          <select value={receipt.category} onChange={(e) => set({ category: e.target.value })}>
            {!saved && <option value="">Подобрать автоматически</option>}
            {Object.entries(data.all_categories).map(([code, title]) => <option key={code} value={code}>{title}</option>)}
          </select>
        </label>
        {receipt.url && (items.length > 0 || saved) && (
          <button type="button" className="link flat" onClick={() => tg?.openLink(receipt.url!)}>Посмотреть чек на сайте налоговой</button>
        )}
        <button className="primary" disabled={!!busy || !day || !receipt.total_tiyin || items.some((i) => !i.name.trim()) || (saved && !touched)}>
          {busy || (saved ? "Сохранить изменения" : "Сохранить")}
        </button>
        {saved ? (
          <div className="pair">
            <button type="button" className="danger" onClick={remove}>Удалить</button>
            <button type="button" onClick={onClose}>Закрыть</button>
          </div>
        ) : (
          <button type="button" className="link" onClick={cancel}>Отмена</button>
        )}
      </form>
    </div>
  );
}

function Quantity({ value, onChange }: { value: number; onChange: (value: number) => void }) {
  const [text, setText] = useState(String(value).replace(".", ","));
  return (
    <input inputMode="decimal" value={text} onChange={(e) => {
      const next = e.target.value.replace(/[^\d.,]/g, "").slice(0, 10);
      setText(next);
      const parsed = Number(next.replace(",", "."));
      if (parsed > 0 && parsed <= 100000) onChange(parsed);
    }} onBlur={() => setText(String(value).replace(".", ","))} />
  );
}

function Picture({ path }: { path: string }) {
  const [url, setUrl] = useState("");
  const [state, setState] = useState("");
  useEffect(() => () => URL.revokeObjectURL(url), [url]);
  const show = async () => {
    if (url) return setUrl("");
    setState("Загружаю…");
    try {
      const file = await loadPhoto(path);
      if (!file.type.startsWith("image/")) return setState("Это PDF. Открыть его можно в чате с ботом: команда /history.");
      setUrl(URL.createObjectURL(file));
      setState("");
    } catch (e) {
      setState((e as ApiError).message);
    }
  };
  return (
    <div className="picture">
      <button type="button" onClick={show}><Icon name="camera" /> {url ? "Скрыть фото" : "Показать фото"}</button>
      {state && <p className="hint">{state}</p>}
      {url && <img src={url} alt="Фото чека" />}
    </div>
  );
}

/** Прислали чек, который уже сохранён: второй раз не пишем, но фото можно добавить. */
export function SameReceipt({ text, same, onOpen, onClose }: {
  text: string;
  same: { id: number; draft: number | null };
  onOpen: (receipt: Receipt) => void;
  onClose: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const run = async (action: () => Promise<unknown>) => {
    setBusy(true);
    try {
      await action();
      onClose();
    } catch (e) {
      setError((e as ApiError).message);
      setBusy(false);
    }
  };
  const open = async () => onOpen(await api<Receipt>("GET", `/receipts/${same.id}`));
  return (
    <section className="ask" role="alert">
      <p>{text}. Второй раз не записываю.{same.draft && "\n\nФото к нему не было. Добавить это? Товары и суммы не изменятся."}</p>
      {error && <p className="error">{error}</p>}
      <div className="pair">
        {same.draft ? (
          <button className="primary" disabled={busy} onClick={() => run(async () => {
            await api("POST", `/receipts/${same.id}/photo`, { draft: same.draft });
            await open();
          })}>Добавить фото</button>
        ) : (
          <button className="primary" disabled={busy} onClick={() => run(open)}>Открыть чек</button>
        )}
        <button className="second" disabled={busy} onClick={() => run(async () => {
          if (same.draft) await api("DELETE", `/receipts/drafts/${same.draft}`);
        })}>{same.draft ? "Не надо" : "Закрыть"}</button>
      </div>
    </section>
  );
}

type Found = { items: (Tx & { hits: Pick<Item, "name" | "total_tiyin">[] })[]; drafts: Receipt[] };

/** Все чеки за всё время. */
export function Receipts({ version, onOpen }: { version: unknown; onOpen: (receipt: Receipt) => void }) {
  const [query, setQuery] = useState("");
  const [day, setDay] = useState("");
  const [found, setFound] = useState<Found | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let old = false;
    const timer = setTimeout(async () => {
      try {
        const result = await api<Found>("GET", `/receipts?q=${encodeURIComponent(query.trim())}${day && `&day=${day}`}`);
        if (!old) {
          setFound(result);
          setError("");
        }
      } catch (e) {
        if (!old) setError((e as ApiError).message);
      }
    }, 300);
    return () => {
      old = true;
      clearTimeout(timer);
    };
  }, [query, day, version]);
  const open = async (id: number) => {
    try {
      onOpen(await api<Receipt>("GET", `/receipts/${id}`));
    } catch (e) {
      setError((e as ApiError).message);
    }
  };
  return (
    <>
      <input type="search" placeholder="Магазин или товар" aria-label="Магазин или товар" maxLength={100} value={query} onChange={(e) => setQuery(e.target.value)} />
      <div className="row">
        <label className="row">Дата<input type="date" value={day} onChange={(e) => setDay(e.target.value)} /></label>
        {day && <button className="link" onClick={() => setDay("")}>Любая дата</button>}
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {!query && !day && found?.drafts.map((d) => (
        <section key={d.draft} className="unsaved">
          <button className="item" onClick={() => onOpen(d)}>
            <Row left={d.shop || "Чек"} right={d.total_tiyin ? money(d.total_tiyin) : "?"} />
            <small className="flag">Не сохранён. Нажмите, чтобы проверить</small>
          </button>
        </section>
      ))}
      {found?.items.map((t) => (
        <section key={t.id}>
          <button className="item" onClick={() => void open(t.id)}>
            <Row left={t.merchant} right={money(t.amount_tiyin)} />
            <small>{showDay(t.happened_at)}</small>
            {t.hits.map((h, i) => <small key={i} className="hit">{h.name}: {money(h.total_tiyin)}</small>)}
          </button>
        </section>
      ))}
      {found && !found.items.length && <p className="hint">{query || day ? "Ничего не нашлось." : "Чеков пока нет."}</p>}
    </>
  );
}
