import { type FormEvent, type ReactNode, useCallback, useEffect, useState } from "react";
import { api, ApiError, groupDigits, money, type Month, tg, toTiyin, type Tx, type Verdict } from "./api";

const TABS = ["Главная", "Операции", "Анализ", "Лишнее", "Настройки"] as const;
type Tab = (typeof TABS)[number];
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

  return (
    <>
      <main>
        {tab !== "Настройки" && (
          <header>
            <button className="arrow" aria-label="Прошлый месяц" onClick={() => setOffset(offset - 1)}>
              ‹
            </button>
            <h1>{title}</h1>
            <button
              className="arrow"
              aria-label="Следующий месяц"
              disabled={offset === 0}
              onClick={() => setOffset(offset + 1)}
            >
              ›
            </button>
          </header>
        )}
        {error && (
          <p className="error" role="alert">
            {error.message}
          </p>
        )}
        {tab === "Главная" && <Home data={data} onAdd={() => setAdding(true)} />}
        {tab === "Операции" && <Operations data={data} act={act} />}
        {tab === "Анализ" && <Analysis data={data} />}
        {tab === "Лишнее" && <Waste data={data} />}
        {tab === "Настройки" && <Settings data={data} act={act} />}
      </main>
      <nav>
        {TABS.map((name) => (
          <button key={name} aria-current={tab === name ? "page" : undefined} onClick={() => setTab(name)}>
            {name}
          </button>
        ))}
      </nav>
      {adding && (
        <AddExpense
          data={data}
          onClose={() => setAdding(false)}
          onSave={async (body) => {
            const saved = await act(api("POST", "/transactions", body));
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
        Приложение сохранит ваш Telegram ID и траты, которые вы запишете. Больше ничего. Удалить всё
        можно в настройках.
      </p>
      <button className="primary" onClick={onAgree}>
        Согласен
      </button>
    </main>
  );
}

function Bar({ percent }: { percent: number }) {
  const level = percent >= 100 ? "over" : percent >= 80 ? "near" : "";
  return (
    <div className="bar">
      <i className={level} style={{ width: `${Math.min(percent, 100)}%` }} />
    </div>
  );
}

function Limits({ data }: { data: Month }) {
  return data.limits.map((l) => {
    const left = l.limit_tiyin - l.spent_tiyin;
    return (
      <section key={l.category}>
        <Row left={`Лимит: ${l.title}`} right={`${l.percent}%`} />
        <Bar percent={l.percent} />
        <small>{left >= 0 ? `Осталось ${money(left)}` : `Больше лимита на ${money(-left)}`}</small>
      </section>
    );
  });
}

function Row({ left, right }: { left: ReactNode; right: ReactNode }) {
  return (
    <div className="row">
      <span>{left}</span>
      <b>{right}</b>
    </div>
  );
}

function Home({ data, onAdd }: { data: Month; onAdd: () => void }) {
  return (
    <>
      <section className="total">
        <small>Потрачено</small>
        <strong>{money(data.total_tiyin)}</strong>
      </section>
      <button className="primary" onClick={onAdd}>
        Добавить расход
      </button>
      <section>
        <Row left="Отмечено «зря»" right={money(data.waste_tiyin)} />
      </section>
      <Limits data={data} />
      {!data.limits.length && <p className="hint">Лимит на месяц можно поставить в настройках.</p>}
    </>
  );
}

function Operations({ data, act }: { data: Month; act: Act }) {
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState<number | null>(null);
  const list = data.transactions.filter((t) =>
    `${t.merchant} ${data.all_categories[t.category]}`.toLowerCase().includes(query.toLowerCase()),
  );
  const patch = (t: Tx, body: object) => act(api("PATCH", `/transactions/${t.id}`, body));
  return (
    <>
      <input type="search" placeholder="Поиск" aria-label="Поиск" value={query} onChange={(e) => setQuery(e.target.value)} />
      {!list.length && <p className="hint">{query ? "Ничего не нашлось." : "Трат пока нет."}</p>}
      {list.map((t) => (
        <section key={t.id}>
          <button className="item" aria-expanded={open === t.id} onClick={() => setOpen(open === t.id ? null : t.id)}>
            <Row left={t.merchant} right={money(t.amount_tiyin)} />
            <small>
              {new Date(t.happened_at).toLocaleDateString("ru-RU", { day: "numeric", month: "short" })}
              {" · "}
              {data.all_categories[t.category]}
              {t.verdict && ` · ${VERDICTS.find(([v]) => v === t.verdict)![1]}`}
            </small>
          </button>
          {open === t.id && (
            <div className="edit">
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
              <CategorySelect data={data} value={t.category} onChange={(category) => patch(t, { category })} />
              <button className="danger" onClick={() => act(api("DELETE", `/transactions/${t.id}`))}>
                Удалить
              </button>
            </div>
          )}
        </section>
      ))}
    </>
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
  const remove = () =>
    tg?.showConfirm("Удалить все траты, лимиты и настройки? Вернуть их не получится.", (ok) => {
      if (ok) void act(api("DELETE", "/me"));
    });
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
            <button className="link" onClick={() => act(api("PUT", "/limits", { category: l.category, amount_tiyin: 0 }))}>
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

function AddExpense(props: { data: Month; onClose: () => void; onSave: (body: object) => Promise<void> }) {
  const [merchant, setMerchant] = useState("");
  const [amount, setAmount] = useState("");
  const [category, setCategory] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    await props.onSave({ merchant, amount_tiyin: toTiyin(amount), category: category || null });
  };
  return (
    <div className="overlay" onClick={props.onClose}>
      <form className="sheet" role="dialog" aria-label="Новый расход" onClick={(e) => e.stopPropagation()} onSubmit={submit}>
        <h2>Новый расход</h2>
        <input autoFocus inputMode="numeric" placeholder="Сумма, сум" aria-label="Сумма" value={amount} onChange={(e) => setAmount(groupDigits(e.target.value))} />
        <input placeholder="На что, например такси" aria-label="На что" maxLength={200} value={merchant} onChange={(e) => setMerchant(e.target.value)} />
        <CategorySelect data={props.data} value={category} onChange={setCategory} first={["", "Категория: автоматически"]} />
        <button className="primary" disabled={busy || !toTiyin(amount) || !merchant.trim()}>
          Сохранить
        </button>
        <button type="button" className="link" onClick={props.onClose}>
          Отмена
        </button>
      </form>
    </div>
  );
}
