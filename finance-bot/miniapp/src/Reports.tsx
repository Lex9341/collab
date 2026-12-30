import { useEffect, useState } from "react";
import { api, ApiError, money, type Period, type Report } from "./api";
import { Icon, Row } from "./ui";

const PERIODS: [Period, string][] = [["day", "День"], ["week", "Неделя"], ["month", "Месяц"]];
const short = (day: string) => day.slice(8) + "." + day.slice(5, 7);
const span = (from: string, to: string) => (from === to ? short(from) : `${short(from)}–${short(to)}`);

/** Отчёт за день, неделю или месяц. Все числа и советы считает сервер. */
export function Reports() {
  const [period, setPeriod] = useState<Period>("week");
  const [offset, setOffset] = useState(0);
  const [report, setReport] = useState<Report | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let actual = true; // быстрые нажатия: старый ответ не должен затереть новый
    api<Report>("GET", `/report?period=${period}&offset=${offset}`)
      .then((r) => actual && (setReport(r), setError("")))
      .catch((e: ApiError) => actual && setError(e.message));
    return () => void (actual = false);
  }, [period, offset]);
  const max = report?.categories[0]?.amount_tiyin ?? 0;
  return (
    <>
      <div className="choices">
        {PERIODS.map(([code, title]) => (
          <button key={code} aria-pressed={period === code} onClick={() => { setPeriod(code); setOffset(0); }}>{title}</button>
        ))}
      </div>
      <header>
        <button className="arrow" aria-label="Раньше" onClick={() => setOffset(offset - 1)}>‹</button>
        <b>{report ? span(report.start, report.end) : "…"}</b>
        <button className="arrow" aria-label="Позже" disabled={offset === 0} onClick={() => setOffset(offset + 1)}>›</button>
      </header>
      {error && <p className="error" role="alert">{error}</p>}
      {report?.empty && <p className="hint">Пока нет данных за это время.</p>}
      {report && !report.empty && (
        <>
          <section className="lines">
            <Row left="Доходы" right={report.income_tiyin ? money(report.income_tiyin) : "Не записаны"} />
            <Row left="Расходы" right={money(report.expense_tiyin)} />
            {report.balance_tiyin !== null && <Row left="Остаток" right={money(report.balance_tiyin)} />}
          </section>
          <section className="lines">
            <h2><Icon name="chart" /> Сравнение с {span(report.before_start, report.before_end)}</h2>
            {report.has_before ? (
              <>
                <Row left="Расходы тогда" right={money(report.before_expense_tiyin)} />
                <Difference value={report.expense_tiyin - report.before_expense_tiyin} />
              </>
            ) : <p className="hint">Сравнить не с чем: записей за то время нет.</p>}
          </section>
          {report.categories.length > 0 && (
            <section>
              <h2><Icon name="tag" /> Куда ушли деньги</h2>
              {report.categories.map((c) => (
                <div key={c.code} className="category">
                  <Row left={c.title} right={money(c.amount_tiyin)} />
                  <div className="bar"><i style={{ width: `${(c.amount_tiyin / max) * 100}%` }} /></div>
                  {report.has_before && <small>Прошлый раз: {money(c.previous_tiyin)}</small>}
                </div>
              ))}
            </section>
          )}
          {report.tips.length > 0 && (
            <section>
              <h2><Icon name="target" /> Советы</h2>
              {report.tips.map((t) => <p key={t} className="tip">{t}</p>)}
            </section>
          )}
        </>
      )}
    </>
  );
}

function Difference({ value }: { value: number }) {
  if (!value) return <Row left="Разница" right="Столько же" />;
  return <Row left={value > 0 ? "Больше на" : "Меньше на"} right={<span className={value > 0 ? "minus" : "plus"}>{money(Math.abs(value))}</span>} />;
}
