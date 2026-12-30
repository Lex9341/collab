import { type FormEvent, useCallback, useEffect, useState } from "react";
import { api, ApiError, ask, groupDigits, type Item, money, type Month, type Receipt, shrink, tg, toTiyin, type Tx, type Verdict } from "./api";
import { Home } from "./Home";
import { UzumSheet } from "./Uzum";
import { Icon, type IconName, Row, titleOf } from "./ui";

const TABS = ["Главная", "Операции", "Анализ", "Лишнее", "Настройки"] as const;
type Tab = (typeof TABS)[number];
const TAB_ICONS: Record<Tab, IconName> = { Главная: "home", Операции: "list", Анализ: "chart", Лишнее: "tag", Настройки: "gear" };
const VERDICTS: [Verdict, string][] = [
  ["need", "Нужно"],
  ["cheaper", "Дешевле"],
  ["waste", "Зря"],
];

export default function App() {
  const [tab, setTab] = useState<Tab>("Главная");
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState<Month | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [adding, setAdding] = useState<Receipt | "manual" | null>(null);

  const load = useCallback(async () => {
    try {
      setData(await api<Month>("GET", `/month?offset=${offset}`));
      setError(null);
    } catch (e) {
      setError(e as ApiError);
    }
  }, [offset]);
  useEffect(() => void load(), [load]);

  /** Выполнить действие и обновить данные. */
  const act = async (action: Promise<unknown>) => {
    try {
      await action;
      await load();
      return true;
    } catch (e) {
      setError(e as ApiError);
      return false;
    }
  };

  const [uzum, setUzum] = useState(false);
  const [reading, setReading] = useState(false);
  const photo = async (file: File) => {
    setError(null);
    setReading(true);
    try {
      setAdding(await api<Receipt>("POST", "/receipts/photo", await shrink(file)));
    } catch (e) {
      setError(e as ApiError);
    } finally {
      setReading(false);
    }
  };

  const scan = () => {
    setError(null);
    if (!tg || !/android|ios/.test(tg.platform) || !tg.isVersionAtLeast("6.4"))
      return setError(new ApiError(0, "Сканер работает в Telegram на телефоне."));
    tg.showScanQrPopup({ text: "Наведите камеру на QR кассового чека" }, (qr) => {
      api<Omit<Receipt, "qr">>("POST", "/receipts/check", { qr })
        .then((r) => setAdding({ ...r, qr }))
        .catch(setError);
      return true;
    });
  };

  if (error?.status === 403)
    return <Consent onAgree={() => act(api("POST", "/consent"))} />;
  if (!data)
    return (
      <main className="center">
        <p>{error ? error.message : "Загрузка…"}</p>
        {error && <button onClick={load}>Повторить</button>}
      </main>
    );

  const title = new Date(data.year, data.month - 1).toLocaleDateString("ru-RU", {
    month: "long",
    year: "numeric",
  });

  const months = (
    <header>
      <button className="arrow" aria-label="Прошлый месяц" onClick={() => setOffset(offset - 1)}>
        ‹
      </button>
      <b>{title}</b>
      <button
        className="arrow"
        aria-label="Следующий месяц"
        disabled={offset === 0}
        onClick={() => setOffset(offset + 1)}
      >
        ›
      </button>
    </header>
  );

  return (
    <>
      <main>
        {tab === "Главная" ? (
          <section className="hello">
            <div>
              <h1>Привет{tg?.initDataUnsafe?.user?.first_name ? `, ${tg.initDataUnsafe.user.first_name}` : ""}!</h1>
              <small>Ваша сводка за месяц</small>
            </div>
            {months}
          </section>
        ) : (
          tab !== "Настройки" && months
        )}
        {error && (
          <p className="error" role="alert">
            {error.message}
          </p>
        )}
        {tab === "Главная" && <Home data={data} reading={reading} onPhoto={photo} onScan={scan} onUzum={() => setUzum(true)} onAdd={() => setAdding("manual")} onTab={setTab} />}
        {tab === "Операции" && <Operations data={data} act={act} />}
        {tab === "Анализ" && <Analysis data={data} />}
        {tab === "Лишнее" && <Waste data={data} />}
        {tab === "Настройки" && <Settings data={data} act={act} />}
      </main>
      <nav>
        {TABS.map((name) => (
          <button key={name} aria-current={tab === name ? "page" : undefined} onClick={() => setTab(name)}>
            <Icon name={TAB_ICONS[name]} />
            {name}
          </button>
        ))}
      </nav>
      {uzum && (
        <UzumSheet
          onClose={() => setUzum(false)}
          onSaved={async () => {
            setUzum(false);
            setOffset(0);
            await load();
          }}
        />
      )}
      {adding && (
        <AddExpense
          data={data}
          receipt={adding === "manual" ? null : adding}
          onClose={() => setAdding(null)}
          onFile={async (file) => api<Receipt>("POST", "/receipts/photo", await shrink(file))}
          onSave={async (body) => {
            const saved = await act(
              api("POST", "/transactions", body).catch(async (e: ApiError) => {
                // 428: похожая запись уже есть, решает человек
                if (e.status !== 428) throw e;
                if (!(await ask(e.message))) throw new ApiError(0, "Не записано: такая запись уже есть.");
                return api("POST", "/transactions", { ...body, repeat_ok: true });
              }),
            );
            setAdding(null);
            if (saved) setOffset(0);
          }}
        />
      )}
    </>
  );
}

type Act = (action: Promise<unknown>) => Promise<boolean>;

function Consent({ onAgree }: { onAgree: () => void }) {
  return (
    <main className="center">
      <h1>Мои расходы</h1>
      <p>
        Приложение сохранит ваш Telegram ID, доходы и траты, которые вы запишете. Больше ничего. Удалить всё
        можно в настройках.
      </p>
      <button className="primary" onClick={onAgree}>
        Согласен
      </button>
    </main>
  );
}

function Operations({ data, act }: { data: Month; act: Act }) {
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState<number | null>(null);
  const list = data.transactions.filter((t) =>
    `${t.merchant} ${titleOf(data, t)}`.toLowerCase().includes(query.toLowerCase()),
  );
  const patch = (t: Tx, body: object) => act(api("PATCH", `/transactions/${t.id}`, body));
  return (
    <>
      <input type="search" placeholder="Поиск" aria-label="Поиск" value={query} onChange={(e) => setQuery(e.target.value)} />
      {!list.length && <p className="hint">{query ? "Ничего не нашлось." : "Записей пока нет."}</p>}
      {list.map((t) => (
        <section key={t.id}>
          <button className="item" aria-expanded={open === t.id} onClick={() => setOpen(open === t.id ? null : t.id)}>
            <Row left={<>{t.merchant}{t.source === "uzum_market" && <em className="uzum-mark">Uzum</em>}</>} right={(t.direction === "income" ? "+" : "") + money(t.amount_tiyin)} />
            <small>
              {new Date(t.happened_at).toLocaleDateString("ru-RU", { day: "numeric", month: "short" })}
              {" · "}
              {titleOf(data, t)}
              {t.verdict && ` · ${VERDICTS.find(([v]) => v === t.verdict)![1]}`}
            </small>
            {t.flags.includes("repeat") && <small className="flag">Повтор: такая же запись есть в этот день</small>}
            {t.flags.includes("big") && <small className="flag">Необычно большая трата</small>}
          </button>
          {open === t.id && (
            <div className="edit">
              <Items items={t.items} />
              {t.source !== "uzum_market" && t.items.some((i) => !i.uzum) && (
                <p className="hint">Нашли такой же товар на Uzum? Отправьте ссылку боту, он сравнит цену.</p>
              )}
              {t.direction === "expense" && (<>
              <div className="choices">
                {VERDICTS.map(([value, label]) => (
                  <button
                    key={value}
                    aria-pressed={t.verdict === value}
                    onClick={() => patch(t, { verdict: t.verdict === value ? null : value })}
                  >
                    {label}
                  </button>
                ))}
              </div>
              <CategorySelect data={data} value={t.category} onChange={async (category) => {
                if (await ask(`Изменить категорию «${t.merchant}» на «${data.all_categories[category]}»?`)) await patch(t, { category });
              }} />
              </>)}
              <button className="danger" onClick={async () => {
                if (await ask(`Удалить «${t.merchant}», ${money(t.amount_tiyin)}?`)) await act(api("DELETE", `/transactions/${t.id}`));
              }}>
                Удалить
              </button>
            </div>
          )}
        </section>
      ))}
    </>
  );
}

function Items({ items, onRemove }: { items: Item[]; onRemove?: (index: number) => void }) {
  if (!items.length) return null;
  return (
    <ul className="items">
      {items.map((item, index) => (
        <li key={index}>
          <span>
            {item.name}
            {item.quantity !== 1 && (
              <small>
                {" "}
                {item.quantity.toLocaleString("ru-RU")} × {money(Math.round(item.total_tiyin / item.quantity))}
              </small>
            )}
            {item.search_url && <UzumPrice item={item} />}
          </span>
          <b>{money(item.total_tiyin)}</b>
          {onRemove && (
            <button type="button" aria-label={`Убрать: ${item.name}`} onClick={() => onRemove(index)}>
              ×
            </button>
          )}
        </li>
      ))}
    </ul>
  );
}

function UzumPrice({ item }: { item: Item }) {
  const { uzum } = item;
  const diff = uzum?.cheaper_tiyin ?? 0;
  return (
    <button type="button" className={diff > 0 ? "link uzum cheaper" : "link uzum"} onClick={() => tg?.openLink(uzum?.url ?? item.search_url!)}>
      {!uzum && "Найти на Uzum"}
      {uzum && `Uzum: ${money(uzum.price_tiyin)}`}
      {diff > 0 && `, дешевле на ${money(diff)}`}
      {diff < 0 && `, дороже на ${money(-diff)}`}
    </button>
  );
}

function CategorySelect(props: { data: Month; value: string; onChange: (code: string) => void; first?: [string, string] }) {
  return (
    <select aria-label="Категория" value={props.value} onChange={(e) => props.onChange(e.target.value)}>
      {props.first && <option value={props.first[0]}>{props.first[1]}</option>}
      {Object.entries(props.data.all_categories).map(([code, title]) => (
        <option key={code} value={code}>
          {title}
        </option>
      ))}
    </select>
  );
}

function Analysis({ data }: { data: Month }) {
  if (!data.categories.length) return <p className="hint">В этом месяце трат нет.</p>;
  const max = data.categories[0].amount_tiyin;
  return (
    <>
      <section>
        <Row left="Этот месяц" right={money(data.total_tiyin)} />
        <Row left="Прошлый месяц" right={money(data.previous_tiyin)} />
      </section>
      <section>
        {data.categories.map((c) => (
          <div key={c.code} className="category">
            <Row left={c.title} right={money(c.amount_tiyin)} />
            <div className="bar">
              <i style={{ width: `${(c.amount_tiyin / max) * 100}%` }} />
            </div>
            <small>Прошлый месяц: {money(c.previous_tiyin)}</small>
          </div>
        ))}
      </section>
    </>
  );
}

function Waste({ data }: { data: Month }) {
  return (
    <>
      <section className="total">
        <small>Можно сэкономить до</small>
        <strong>{money(data.saving_tiyin)}</strong>
      </section>
      {data.findings.map((f) => (
        <section key={f.kind + f.text}>{f.text}</section>
      ))}
      {!data.findings.length && (
        <p className="hint">Пока ничего не нашлось. Отмечайте покупки кнопкой «Зря» в операциях.</p>
      )}
      {!data.enough_history && <p className="hint">Сравнение с обычными тратами появится после 3 месяцев.</p>}
    </>
  );
}

function Settings({ data, act }: { data: Month; act: Act }) {
  const [category, setCategory] = useState("total");
  const [amount, setAmount] = useState("");
  const save = async (e: FormEvent) => {
    e.preventDefault();
    if (await act(api("PUT", "/limits", { category, amount_tiyin: toTiyin(amount) }))) setAmount("");
  };
  const remove = async () => {
    if (await ask("Удалить все доходы, траты, лимиты и настройки? Вернуть их не получится.")) await act(api("DELETE", "/me"));
  };
  return (
    <>
      <h1>Настройки</h1>
      <section>
        <h2>Лимиты на месяц</h2>
        {data.limits.map((l) => (
          <div className="row" key={l.category}>
            <span>
              {l.title}: {money(l.limit_tiyin)}
            </span>
            <button className="link" onClick={async () => {
              if (await ask(`Убрать лимит «${l.title}»?`)) await act(api("PUT", "/limits", { category: l.category, amount_tiyin: 0 }));
            }}>
              Убрать
            </button>
          </div>
        ))}
        <form onSubmit={save}>
          <CategorySelect data={data} value={category} onChange={setCategory} first={["total", "Весь месяц"]} />
          <input inputMode="numeric" placeholder="Сумма, сум" aria-label="Сумма лимита" value={amount} onChange={(e) => setAmount(groupDigits(e.target.value))} />
          <button className="primary" disabled={!toTiyin(amount)}>
            Поставить лимит
          </button>
        </form>
      </section>
      <section>
        <h2>Мои данные</h2>
        <p>Скачать траты в CSV: отправьте боту команду /export.</p>
        <button className="danger" onClick={remove}>
          Удалить все данные
        </button>
      </section>
    </>
  );
}

/** Дата телефона в виде 2026-12-30. */
const dayOf = (d: Date) =>
  `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

function AddExpense(props: { data: Month; receipt: Receipt | null; onClose: () => void; onFile: (file: File) => Promise<Receipt>; onSave: (body: object) => Promise<void> }) {
  // Скачанный с сайта чек дополняет то, что дал QR
  const [file, setFile] = useState<Receipt | null>(null);
  const [fileError, setFileError] = useState("");
  const receipt = file ? { ...file, ...props.receipt, shop: file.shop, total_tiyin: file.total_tiyin, items: file.items, guessed: file.guessed } : props.receipt;
  const [merchant, setMerchant] = useState(receipt?.shop ?? "");
  const [amount, setAmount] = useState(
    receipt?.total_tiyin ? groupDigits(String(Math.round(receipt.total_tiyin / 100))) : "",
  );
  const [items, setItems] = useState(receipt?.items ?? []);
  const sum = items.reduce((total, item) => total + item.total_tiyin, 0);
  // Копейки с чека сохраняем, если человек не менял сумму
  const read = receipt?.total_tiyin ?? 0;
  const tiyin = toTiyin(amount) === Math.round(read / 100) * 100 && read ? read : toTiyin(amount);
  const [category, setCategory] = useState("");
  const [income, setIncome] = useState(false);
  const today = dayOf(new Date());
  const readDay = receipt?.happened_at ? dayOf(new Date(receipt.happened_at)) : today;
  const [day, setDay] = useState(readDay);
  // День не меняли: оставляем точное время. Другой день: время неизвестно, ставим полдень
  const happened = day === readDay ? (receipt?.happened_at ?? null) : day === today ? null : new Date(`${day}T12:00`).toISOString();
  const [busy, setBusy] = useState(false);
  const load = async (picked: File) => {
    setBusy(true);
    setFileError("");
    try {
      const read = await props.onFile(picked);
      if (props.receipt?.number && read.number && read.number !== props.receipt.number)
        throw new ApiError(0, `Это другой чек: №${read.number}, а вы сканировали №${props.receipt.number}.`);
      setFile(read);
      setItems(read.items ?? []);
      setMerchant(merchant || read.shop || "");
      if (read.total_tiyin) setAmount(groupDigits(String(Math.round(read.total_tiyin / 100))));
    } catch (e) {
      setFileError((e as ApiError).message);
    } finally {
      setBusy(false);
    }
  };
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    await props.onSave({
      merchant,
      amount_tiyin: tiyin,
      direction: income ? "income" : "expense",
      category: income ? null : category || null,
      qr: receipt?.qr,
      happened_at: happened,
      items,
    });
  };
  return (
    <div className="overlay" onClick={props.onClose}>
      <form className="sheet" role="dialog" aria-label="Новая запись" onClick={(e) => e.stopPropagation()} onSubmit={submit}>
        <h2>{receipt ? "Проверьте чек" : "Новая запись"}</h2>
        {!receipt && (
          <div className="choices">
            <button type="button" aria-pressed={!income} onClick={() => setIncome(false)}>Расход</button>
            <button type="button" aria-pressed={income} onClick={() => setIncome(true)}>Доход</button>
          </div>
        )}
        {receipt && (
          <>
            <p>
              {receipt.happened_at &&
                `Покупка ${new Date(receipt.happened_at).toLocaleString("ru-RU", { day: "numeric", month: "long", hour: "2-digit", minute: "2-digit" })}. `}
              {receipt.number && `Чек №${receipt.number}.`}
            </p>
            {!items.length && receipt.url && (
              <div className="tip steps">
                <p>В самом QR нет суммы и товаров. Чтобы они заполнились сами:</p>
                <ol>
                  <li>Откройте чек и нажмите вверху значок «скачать».</li>
                  <li>Вернитесь сюда и выберите скачанный PDF.</li>
                </ol>
                <div className="pair">
                  <button type="button" onClick={() => tg?.openLink(receipt.url!)}>1. Открыть чек</button>
                  <label className="photo second" aria-disabled={busy}>
                    <span>{busy ? "Читаю…" : "2. Выбрать PDF"}</span>
                    <input type="file" accept="application/pdf,image/*" disabled={busy} onChange={(e) => {
                      const picked = e.target.files?.[0];
                      e.target.value = "";
                      if (picked) void load(picked);
                    }} />
                  </label>
                </div>
                <p className="hint">Или просто введите сумму ниже.</p>
              </div>
            )}
            {fileError && <p className="error" role="alert">{fileError}</p>}
            <Items items={items} onRemove={(index) => setItems(items.filter((_, i) => i !== index))} />
            {items.length > 0 && (
              <p className={sum === tiyin ? "hint" : "error"}>
                {sum === tiyin
                  ? "Сумма товаров сошлась с итогом."
                  : `Товаров на ${money(sum)}, это не равно итогу. Проверьте сумму по чеку.`}
              </p>
            )}
            {receipt.guessed && (
              <p className="error">Цена «{receipt.guessed}» прочиталась не полностью, она вычислена по итогу. Проверьте её.</p>
            )}
            {receipt.url && items.length > 0 && (
              <button type="button" className="link" onClick={() => tg?.openLink(receipt.url!)}>
                Посмотреть чек на сайте налоговой
              </button>
            )}
          </>
        )}
        <input autoFocus={!tiyin && !receipt} inputMode="numeric" placeholder="Сумма, сум" aria-label="Сумма" value={amount} onChange={(e) => setAmount(groupDigits(e.target.value))} />
        <input placeholder={income ? "Откуда, например зарплата" : "На что, например такси"} aria-label={income ? "Откуда" : "На что"} maxLength={200} value={merchant} onChange={(e) => setMerchant(e.target.value)} />
        {!receipt && !income && /зарплат|стипенди|доход|oylik|maosh/i.test(merchant) && (
          <p className="tip">
            Похоже на доход, а выбран расход.{" "}
            <button type="button" className="link" onClick={() => setIncome(true)}>Это доход</button>
          </p>
        )}
        {!receipt?.qr && (
          <label className="row">
            Дата
            <input type="date" required max={today} value={day} onChange={(e) => setDay(e.target.value)} />
          </label>
        )}
        {!income && <CategorySelect data={props.data} value={category} onChange={setCategory} first={["", "Категория: автоматически"]} />}
        <button className="primary" disabled={busy || !day || !toTiyin(amount) || !merchant.trim()}>
          Сохранить
        </button>
        <button type="button" className="link" onClick={props.onClose}>
          Отмена
        </button>
      </form>
    </div>
  );
}
