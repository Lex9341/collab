import { type FormEvent, useCallback, useEffect, useState } from "react";
import { api, ApiError, ask, groupDigits, type Item, money, type Month, type Receipt, shrink, tg, toTiyin, type Tx, type Verdict } from "./api";
import { Home } from "./Home";
import { Reports } from "./Reports";
import { PaymeSheet } from "./Payme";
import { Receipts, ReceiptSheet, SameReceipt } from "./Receipt";
import { UzumSheet } from "./Uzum";
import { Icon, type IconName, Mark, Row, titleOf } from "./ui";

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
  const [adding, setAdding] = useState(false);
  const [receipt, setReceipt] = useState<Receipt | null>(null);
  const [history, setHistory] = useState(false);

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
  const [payme, setPayme] = useState(false);
  const [reading, setReading] = useState(false);
  const photo = async (file: File) => {
    setError(null);
    setReading(true);
    try {
      setReceipt(await api<Receipt>("POST", "/receipts/photo", await shrink(file)));
    } catch (e) {
      setError(e as ApiError);
      window.scrollTo({ top: 0 }); // ответ наверху, а кнопка фото ниже
    } finally {
      setReading(false);
    }
  };

  const scan = () => {
    setError(null);
    if (!tg || !/android|ios/.test(tg.platform) || !tg.isVersionAtLeast("6.4"))
      return setError(new ApiError(0, "Сканер работает в Telegram на телефоне."));
    tg.showScanQrPopup({ text: "Наведите камеру на QR кассового чека" }, (qr) => {
      api<Receipt>("POST", "/receipts/check", { qr })
        .then(setReceipt)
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
          tab !== "Настройки" && tab !== "Анализ" && !(tab === "Операции" && history) && months
        )}
        {error?.same ? (
          <SameReceipt text={error.message} same={error.same} onOpen={setReceipt} onClose={() => setError(null)} />
        ) : error && (
          <p className="error" role="alert">
            {error.message}
          </p>
        )}
        {reading && <p className="hint" role="status">Читаю чек. Это до минуты, не закрывайте приложение.</p>}
        {tab === "Главная" && <Home data={data} reading={reading} onPhoto={photo} onScan={scan} onUzum={() => setUzum(true)} onPayme={() => setPayme(true)} onAdd={() => setAdding(true)} onTab={setTab} />}
        {tab === "Операции" && (
          <div className="pair">
            <button aria-pressed={!history} onClick={() => setHistory(false)}>Все записи</button>
            <button aria-pressed={history} onClick={() => setHistory(true)}>Чеки</button>
          </div>
        )}
        {tab === "Операции" && !history && <Operations data={data} act={act} onReceipt={(id) => api<Receipt>("GET", `/receipts/${id}`).then(setReceipt).catch(setError)} />}
        {tab === "Операции" && history && <Receipts version={data} onOpen={setReceipt} />}
        {tab === "Анализ" && <Reports />}
        {tab === "Лишнее" && <Waste data={data} />}
        {tab === "Настройки" && <Settings data={data} act={act} />}
      </main>
      <nav>
        {TABS.map((name) => (
          <button key={name} aria-current={tab === name ? "page" : undefined} onClick={() => { setTab(name); setError(null); }}>
            <Icon name={TAB_ICONS[name]} />
            {name}
          </button>
        ))}
      </nav>
      {payme && (
        <PaymeSheet
          onClose={() => setPayme(false)}
          onSaved={async () => {
            setPayme(false);
            setOffset(0);
            await load();
          }}
        />
      )}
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
      {receipt && <ReceiptSheet data={data} receipt={receipt} onClose={() => setReceipt(null)} onChanged={load} />}
      {adding && (
        <AddExpense
          data={data}
          onClose={() => setAdding(false)}
          onSave={async (body) => {
            const saved = await act(
              api("POST", "/transactions", body).catch(async (e: ApiError) => {
                // 428: похожая запись уже есть, решает человек
                if (e.status !== 428) throw e;
                if (!(await ask(e.message))) throw new ApiError(0, "Не записано: такая запись уже есть.");
                return api("POST", "/transactions", { ...body, repeat_ok: true });
              }),
            );
            setAdding(false);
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
        Приложение сохранит ваш Telegram ID, доходы и траты, которые вы запишете, и фото чеков, которые вы
        пришлёте. Больше ничего. Удалить всё можно в настройках.
      </p>
      <button className="primary" onClick={onAgree}>
        Согласен
      </button>
    </main>
  );
}

function Operations({ data, act, onReceipt }: { data: Month; act: Act; onReceipt: (id: number) => void }) {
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
            <Row left={<>{t.merchant}<Mark source={t.source} /></>} right={(t.direction === "income" ? "+" : "") + money(t.amount_tiyin)} />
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
              {t.source.startsWith("receipt_") && <button onClick={() => onReceipt(t.id)}>Открыть чек: фото и правка</button>}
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

function Items({ items }: { items: Item[] }) {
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
                {item.quantity.toLocaleString("ru-RU")} × {money(Math.round((item.total_tiyin + (item.discount_tiyin ?? 0)) / item.quantity))}
              </small>
            )}
            {!!item.discount_tiyin && <small> скидка {money(item.discount_tiyin)}</small>}
            {item.search_url && <UzumPrice item={item} />}
          </span>
          <b>{item.total_tiyin ? money(item.total_tiyin) : "цена не указана"}</b>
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
  const [title, setTitle] = useState(data.goal?.title ?? "");
  const [target, setTarget] = useState(data.goal ? groupDigits(String(Math.round(data.goal.goal_tiyin / 100))) : "");
  const saveGoal = async (e: FormEvent) => {
    e.preventDefault();
    await act(api("PUT", "/goal", { title, amount_tiyin: toTiyin(target) }));
  };
  const remove = async () => {
    if (await ask("Удалить все доходы, траты, чеки с фото, лимиты, цель и настройки? Вернуть их не получится. Из ежедневных копий они исчезнут через 30 дней.")) await act(api("DELETE", "/me"));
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
        <h2>Цель накоплений</h2>
        {data.goal && (
          <div className="row">
            <span>{data.goal.title}: {money(data.goal.goal_tiyin)}</span>
            <button className="link" onClick={async () => {
              if ((await ask(`Убрать цель «${data.goal!.title}»?`)) && (await act(api("PUT", "/goal", { title: "", amount_tiyin: 0 })))) {
                setTitle("");
                setTarget("");
              }
            }}>
              Убрать
            </button>
          </div>
        )}
        <form onSubmit={saveGoal}>
          <input placeholder="На что, например ноутбук" aria-label="На что копите" maxLength={100} value={title} onChange={(e) => setTitle(e.target.value)} />
          <input inputMode="numeric" placeholder="Сумма, сум" aria-label="Сумма цели" value={target} onChange={(e) => setTarget(groupDigits(e.target.value))} />
          <button className="primary" disabled={!toTiyin(target) || !title.trim()}>{data.goal ? "Изменить цель" : "Поставить цель"}</button>
        </form>
      </section>
      <section>
        <h2>Мои данные</h2>
        <p>
          Копия базы и фото чеков делается каждый день.{" "}
          {data.copied_at ? `Последняя: ${new Date(data.copied_at).toLocaleString("ru-RU", { day: "numeric", month: "long", hour: "2-digit", minute: "2-digit" })}.` : "Готовой копии пока нет."}
        </p>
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

function AddExpense(props: { data: Month; onClose: () => void; onSave: (body: object) => Promise<void> }) {
  const [merchant, setMerchant] = useState("");
  const [amount, setAmount] = useState("");
  const [category, setCategory] = useState("");
  const [income, setIncome] = useState(false);
  const today = dayOf(new Date());
  const [day, setDay] = useState(today);
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    await props.onSave({
      merchant,
      amount_tiyin: toTiyin(amount),
      direction: income ? "income" : "expense",
      category: income ? null : category || null,
      // Другой день: время неизвестно, ставим полдень
      happened_at: day === today ? null : new Date(`${day}T12:00`).toISOString(),
    });
  };
  return (
    <div className="overlay" onClick={props.onClose}>
      <form className="sheet" role="dialog" aria-label="Новая запись" onClick={(e) => e.stopPropagation()} onSubmit={submit}>
        <h2>Новая запись</h2>
        <div className="choices">
          <button type="button" aria-pressed={!income} onClick={() => setIncome(false)}>Расход</button>
          <button type="button" aria-pressed={income} onClick={() => setIncome(true)}>Доход</button>
        </div>
        <input autoFocus inputMode="numeric" placeholder="Сумма, сум" aria-label="Сумма" value={amount} onChange={(e) => setAmount(groupDigits(e.target.value))} />
        <input placeholder={income ? "Откуда, например зарплата" : "На что, например такси"} aria-label={income ? "Откуда" : "На что"} maxLength={200} value={merchant} onChange={(e) => setMerchant(e.target.value)} />
        {!income && /зарплат|стипенди|доход|oylik|maosh/i.test(merchant) && (
          <p className="tip">
            Похоже на доход, а выбран расход.{" "}
            <button type="button" className="link" onClick={() => setIncome(true)}>Это доход</button>
          </p>
        )}
        <label className="row">
          Дата
          <input type="date" required max={today} value={day} onChange={(e) => setDay(e.target.value)} />
        </label>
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
