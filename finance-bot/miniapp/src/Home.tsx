import { type PointerEvent, type ReactNode, useState } from "react";
import { money, type Month, shortMoney } from "./api";
import { Bar, Icon, type IconName, Mark, titleOf } from "./ui";

const EMPTY = "Пока нет данных";
/** Цвет закреплён за категорией и не зависит от места в списке. */
const COLORS: Record<string, string> = {
  food: "#3987e5", transport: "#d95926", clothes: "#199e70", comm: "#c98500",
  study: "#d55181", fun: "#008300", other: "#7d86a8",
};
const EMOJI: Record<string, string> = {
  food: "🛒", transport: "🚕", clothes: "👕", comm: "📱", study: "📚", fun: "🎬", other: "📦", income: "💰",
};
type Day = Month["days"][number];

export function Home({ data, reading, onPhoto, onAdd, onScan, onUzum, onPayme, onTab }: {
  data: Month;
  reading: boolean;
  onPhoto: (file: File) => void;
  onAdd: () => void;
  onScan: () => void;
  onUzum: () => void;
  onPayme: () => void;
  onTab: (tab: "Операции" | "Настройки") => void;
}) {
  const days = running(data.days);
  const balance = data.income_tiyin - data.total_tiyin;
  return (
    <>
      <Stat tone="green" icon="up" title="Доходы" value={data.income_tiyin} line={days.map((d) => d.income_tiyin)}>
        <Change now={data.income_tiyin} before={data.before_income_tiyin} good="up" data={data} />
      </Stat>
      <Stat tone="red" icon="down" title="Расходы" value={data.total_tiyin} line={days.map((d) => d.expense_tiyin)}>
        <Change now={data.total_tiyin} before={data.before_expense_tiyin} good="down" data={data} />
      </Stat>
      <Stat tone="blue" icon="wallet" title="Остаток за месяц" value={data.income_tiyin ? balance : null}>
        <small>{data.income_tiyin ? "Доходы минус расходы" : "Запишите доход, и я посчитаю"}</small>
      </Stat>
      <Stat tone="violet" icon="cup" title="Накопления" value={data.saved_tiyin}>
        <small>{data.saved_tiyin === null ? "Запишите доход, и я посчитаю" : "Доходы минус расходы за всё время"}</small>
      </Stat>

      {data.budget ? <Today budget={data.budget} /> : (
        <section>
          <h2><Icon name="target" /> Можно потратить сегодня</h2>
          <p className="hint">Задайте лимит на месяц, и я посчитаю.</p>
          <button className="link flat" onClick={() => onTab("Настройки")}>Задать лимит</button>
        </section>
      )}
      <Goal goal={data.goal} onSettings={() => onTab("Настройки")} />

      <button className="primary scan" onClick={onScan} disabled={reading}>
        <Icon name="qr" />
        <span>Сканировать QR<small>с кассового чека</small></span>
      </button>
      <div className="pair">
      <label className="photo second" aria-disabled={reading}>
        <span><Icon name="camera" /> {reading ? "Читаю…" : "Фото чека"}</span>
        <input
          type="file"
          accept="image/*,application/pdf"
          disabled={reading}
          onChange={(e) => {
            const file = e.target.files?.[0];
            e.target.value = "";
            if (file) onPhoto(file);
          }}
        />
      </label>
        <button onClick={onAdd}><Icon name="plus" /> Вручную</button>
      </div>
      <section className="shots">
        <small>Загрузить скриншот</small>
        <div className="pair">
          <button className="uzum-open" onClick={onUzum}><Icon name="bag" /> Uzum</button>
          <button className="uzum-open payme" onClick={onPayme}><Icon name="wallet" /> Payme</button>
        </div>
      </section>

      <section>
        <h2><Icon name="chart" /> График за месяц</h2>
        {data.transactions.length ? <Chart days={days} month={data.month} /> : <p className="hint">{EMPTY}</p>}
      </section>
      <section>
        <h2><Icon name="tag" /> Расходы по категориям</h2>
        {data.categories.length ? <Donut data={data} /> : <p className="hint">{EMPTY}</p>}
      </section>
      <Budget data={data} onSettings={() => onTab("Настройки")} />
      <section>
        <div className="row">
          <h2>Последние операции</h2>
          {data.transactions.length > 0 && <button className="link" onClick={() => onTab("Операции")}>Все →</button>}
        </div>
        {!data.transactions.length && <p className="hint">{EMPTY}</p>}
        <ul className="recent">
          {data.transactions.slice(0, 5).map((t) => (
            <li key={t.id}>
              <i aria-hidden="true">{EMOJI[t.category]}</i>
              <span>
                {t.merchant}
                <Mark source={t.source} />
                <small>{dayName(t.happened_at)} · {titleOf(data, t)}</small>
              </span>
              <b className={t.direction === "income" ? "plus" : "minus"}>
                {t.direction === "income" ? "+" : "−"}{money(t.amount_tiyin)}
              </b>
            </li>
          ))}
        </ul>
      </section>
    </>
  );
}

function dayName(iso: string) {
  const date = new Date(iso);
  const start = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const ago = Math.round((start(new Date()) - start(date)) / 86400000);
  return ago === 0 ? "Сегодня" : ago === 1 ? "Вчера" : date.toLocaleDateString("ru-RU", { day: "numeric", month: "short" });
}

/** Суммы с начала месяца по каждый день. */
function running(days: Day[]): Day[] {
  let income = 0, expense = 0;
  return days.map((d) => ({
    day: d.day,
    income_tiyin: (income += d.income_tiyin),
    expense_tiyin: (expense += d.expense_tiyin),
  }));
}

function Stat(props: { tone: string; icon: IconName; title: string; value: number | null; line?: number[]; children: ReactNode }) {
  const { line = [], value } = props;
  const max = Math.max(...line, 0);
  const points = line.map((v, i) => `${(i / (line.length - 1)) * 80},${26 - (v / max) * 22}`).join(" ");
  return (
    <section className={`stat ${props.tone}`}>
      <span className="badge"><Icon name={props.icon} /></span>
      <div>
        <small>{props.title}</small>
        <strong className={value ? "" : "none"}>{value ? money(value) : value === 0 && !line.length ? money(0) : EMPTY}</strong>
        {props.children}
      </div>
      {max > 0 && line.length > 1 && (
        <svg className="spark" viewBox="0 0 80 28" aria-hidden="true"><polyline points={points} /></svg>
      )}
    </section>
  );
}

/** Сравнение с прошлым месяцем. Если сравнивать не с чем, ничего не пишем. */
function Change({ now, before, good, data }: { now: number; before: number; good: "up" | "down"; data: Month }) {
  if (!before || !now) return null;
  const percent = Math.round(((now - before) / before) * 100);
  const way = percent > 0 ? "up" : percent < 0 ? "down" : "";
  const name = new Date(data.year, data.month - 2).toLocaleDateString("ru-RU", { month: "short" }).replace(".", "");
  return (
    <small>
      <b className={!way ? "" : way === good ? "plus" : "minus"}>{way === "up" ? "↑ +" : way === "down" ? "↓ " : ""}{percent}%</b>{" "}
      к {data.same_days ? `1–${data.days.length} ` : ""}{name}
    </small>
  );
}

/** Круглый шаг сетки: 1, 2 или 5 на степень десяти. */
function step(max: number) {
  const power = 10 ** Math.floor(Math.log10(max / 4));
  return [1, 2, 5, 10].map((n) => n * power).find((n) => n * 4 >= max)!;
}

function Chart({ days, month }: { days: Day[]; month: number }) {
  const [at, setAt] = useState<number | null>(null);
  const W = 340, H = 190, left = 54, right = 8, top = 8, bottom = 24;
  const last = days[days.length - 1];
  const grid = step(Math.max(last.income_tiyin, last.expense_tiyin));
  const count = Math.ceil(Math.max(last.income_tiyin, last.expense_tiyin) / grid);
  const x = (i: number) => left + (days.length > 1 ? i / (days.length - 1) : 0.5) * (W - left - right);
  const y = (v: number) => top + (1 - v / (grid * count)) * (H - top - bottom);
  const line = (key: "income_tiyin" | "expense_tiyin") => days.map((d, i) => `${x(i)},${y(d[key])}`).join(" ");
  const pick = (e: PointerEvent<SVGSVGElement>) => {
    const box = e.currentTarget.getBoundingClientRect();
    const place = (((e.clientX - box.left) / box.width) * W - left) / (W - left - right);
    setAt(Math.max(0, Math.min(days.length - 1, Math.round(place * (days.length - 1)))));
  };
  const shown = at === null ? null : days[at];
  const ticks = [...new Set([0, 1, 2, 3].map((n) => Math.round((n / 3) * (days.length - 1))))];
  const label = (day: number) => `${day}.${String(month).padStart(2, "0")}`;
  const now = shown ?? last;
  return (
    <>
      <div className="legend" aria-live="polite">
        <span className="hint">{shown ? `На ${label(now.day)}` : "С начала месяца"}</span>
        <span><i className="line-income" />Доходы <b>{money(now.income_tiyin)}</b></span>
        <span><i className="line-expense" />Расходы <b>{money(now.expense_tiyin)}</b></span>
        {now.income_tiyin > 0 && <span>Остаток <b>{money(now.income_tiyin - now.expense_tiyin)}</b></span>}
      </div>
      <svg
        className="chart" viewBox={`0 0 ${W} ${H}`} tabIndex={0} role="img"
        aria-label="Доходы и расходы с начала месяца. Стрелки влево и вправо меняют день."
        onPointerDown={pick} onPointerMove={pick} onPointerLeave={() => setAt(null)} onBlur={() => setAt(null)}
        onKeyDown={(e) => {
          const move = e.key === "ArrowLeft" ? -1 : e.key === "ArrowRight" ? 1 : 0;
          if (move) setAt(Math.max(0, Math.min(days.length - 1, (at ?? days.length - 1) + move)));
        }}
      >
        {Array.from({ length: count + 1 }, (_, n) => (
          <g key={n}>
            <line className="grid" x1={left} x2={W - right} y1={y(n * grid)} y2={y(n * grid)} />
            <text x={left - 8} y={y(n * grid) + 4} textAnchor="end">{shortMoney(n * grid)}</text>
          </g>
        ))}
        {ticks.map((i) => (
          <text key={i} x={x(i)} y={H - 6} textAnchor={days.length > 1 && i === days.length - 1 ? "end" : "middle"}>{label(days[i].day)}</text>
        ))}
        {at !== null && <line className="cross" x1={x(at)} x2={x(at)} y1={top} y2={H - bottom} />}
        <polyline className="line-income" points={line("income_tiyin")} />
        <polyline className="line-expense" points={line("expense_tiyin")} />
        {(["income", "expense"] as const).map((key) => (
          <circle key={key} className={`line-${key}`} r="4" cx={x(at ?? days.length - 1)} cy={y(now[`${key}_tiyin`])} />
        ))}
      </svg>
    </>
  );
}

function Donut({ data }: { data: Month }) {
  const R = 40, length = 2 * Math.PI * R;
  // Порядок секторов постоянный, список справа от большей суммы к меньшей
  const order = Object.keys(data.all_categories);
  const parts = [...data.categories].sort((a, b) => order.indexOf(a.code) - order.indexOf(b.code));
  const gap = parts.length > 1 ? 2 : 0;
  let start = 0;
  return (
    <div className="donut">
      <svg viewBox="0 0 100 100" aria-hidden="true">
        {parts.map((c) => {
          const size = (c.amount_tiyin / data.total_tiyin) * length;
          const offset = -start;
          start += size;
          return (
            <circle key={c.code} cx="50" cy="50" r={R} transform="rotate(-90 50 50)" stroke={COLORS[c.code]}
              strokeDasharray={`${Math.max(size - gap, 0.8)} ${length}`} strokeDashoffset={offset} />
          );
        })}
        <text x="50" y="49" textAnchor="middle">{shortMoney(data.total_tiyin)}</text>
        <text className="sub" x="50" y="60" textAnchor="middle">Всего</text>
      </svg>
      <ul>
        {data.categories.map((c) => {
          const percent = (c.amount_tiyin / data.total_tiyin) * 100;
          return (
            <li key={c.code}>
              <i style={{ background: COLORS[c.code] }} />
              <span>{c.title}<small>{money(c.amount_tiyin)}</small></span>
              <b>{percent < 1 ? "<1" : Math.round(percent)}%</b>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

/** Остаток месячного лимита, разделённый на оставшиеся дни. */
function Today({ budget: b }: { budget: NonNullable<Month["budget"]> }) {
  const over = b.left_tiyin < 0 || b.can_tiyin < 0;
  return (
    <section className={over ? "today over" : "today"}>
      <h2><Icon name="target" /> Можно потратить сегодня</h2>
      <strong>{money(over ? 0 : b.can_tiyin)}</strong>
      {b.norm_tiyin > 0 && <Bar percent={(b.today_tiyin / b.norm_tiyin) * 100} />}
      <div className="row">
        <span>{money(b.today_tiyin)}<small>Потрачено сегодня</small></span>
        <span className="end">{money(b.norm_tiyin)}<small>Норма на день</small></span>
      </div>
      <p className={over ? "tip error" : "tip"}>
        {b.left_tiyin < 0
          ? `Лимит на месяц превышен на ${money(-b.left_tiyin)}`
          : over
            ? `Сегодня потрачено на ${money(-b.can_tiyin)} больше нормы`
            : `До конца месяца ${money(b.left_tiyin)}, дней: ${b.days_left}`}
      </p>
    </section>
  );
}

function Goal({ goal, onSettings }: { goal: Month["goal"]; onSettings: () => void }) {
  return (
    <section>
      <div className="row">
        <h2><Icon name="cup" /> {goal ? goal.title : "Цель накоплений"}</h2>
        <button className="link" onClick={onSettings}>{goal ? "Изменить" : "Задать"}</button>
      </div>
      {!goal && <p className="hint">Например, ноутбук за 5 000 000 сум.</p>}
      {goal && (
        <div className="goal">
          <div className="bar" role="progressbar" aria-label="Накоплено" aria-valuenow={goal.percent}><i style={{ width: `${goal.percent}%` }} /></div>
          <div className="row">
            <span>{goal.saved_tiyin === null ? EMPTY : money(goal.saved_tiyin)}<small>Накоплено, {goal.percent}%</small></span>
            <span className="end">{money(goal.goal_tiyin)}<small>Цель</small></span>
          </div>
          <p className="tip">
            {goal.saved_tiyin === null ? "Запишите доход, и я посчитаю накопления." : goal.left_tiyin ? `Не хватает ${money(goal.left_tiyin)}` : "Цель достигнута!"}
          </p>
        </div>
      )}
    </section>
  );
}

function Budget({ data, onSettings }: { data: Month; onSettings: () => void }) {
  return (
    <section>
      <div className="row">
        <h2><Icon name="target" /> Бюджет месяца</h2>
        <button className="link" onClick={onSettings}>{data.limits.length ? "Изменить" : "Задать"}</button>
      </div>
      {!data.limits.length && <p className="hint">{EMPTY}. Задайте лимит на месяц.</p>}
      {data.limits.map((l) => {
        const left = l.limit_tiyin - l.spent_tiyin;
        return (
          <div key={l.category} className="budget">
            <div className="row"><span>{l.title}</span><small>{l.percent}% использовано</small></div>
            <Bar percent={l.percent} />
            <div className="row"><span>{money(l.spent_tiyin)}<small>Потрачено</small></span><span className="end">{money(l.limit_tiyin)}<small>Лимит</small></span></div>
            <p className={left < 0 ? "tip error" : "tip"}>
              {left >= 0 ? `Осталось ${money(left)}` : `Больше лимита на ${money(-left)}`}
            </p>
          </div>
        );
      })}
    </section>
  );
}
