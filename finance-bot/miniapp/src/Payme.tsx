import { type FormEvent, useState } from "react";
import { api, ApiError, groupDigits, money, type Payment, shrink, toTiyin } from "./api";
import { Icon } from "./ui";

type Entry = Payment & { include: boolean | null; another: boolean; editing: boolean };

const today = () => new Date(Date.now() + 5 * 3600000).toISOString().slice(0, 10); // Ташкент
const showDay = (at: string) => at.slice(0, 10).split("-").reverse().join(".");
const chosen = (e: Entry) => e.include === true && (!e.old || e.another);
const skipped = (e: Entry) => (e.old && !e.another) || e.include === false;
const same = (a: Payment, b: Payment) => a.at !== null && a.at === b.at && a.amount_tiyin === b.amount_tiyin && a.name === b.name;

export function PaymeSheet({ onClose, onSaved }: { onClose: () => void; onSaved: () => Promise<void> }) {
  const [entries, setEntries] = useState<Entry[]>([]);
  const [cut, setCut] = useState(false);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const change = (index: number, patch: Partial<Entry>) =>
    setEntries((all) => all.map((e, i) => (i === index ? { ...e, ...patch } : e)));

  const load = async (files: File[]) => {
    setError("");
    let list = entries;
    let partly = false;
    for (const [n, file] of files.entries()) {
      setBusy(files.length > 1 ? `Читаю ${n + 1} из ${files.length}…` : "Читаю…");
      try {
        const read = await api<{ items: Payment[]; cut: number }>("POST", "/payme/read", await shrink(file));
        for (const p of read.items)
          if (!list.some((e) => same(e, p)))
            list = [...list, { ...p, include: p.ask ? null : true, another: false, editing: !p.amount_tiyin || !p.at }];
        partly ||= read.cut > 0;
      } catch (e) {
        setError((e as ApiError).message);
      }
    }
    setEntries(list);
    setCut(partly);
    setBusy("");
  };

  const picked = entries.filter(chosen);
  const sum = (way: string) => picked.reduce((all, e) => all + (e.direction === way ? e.amount_tiyin : 0), 0);
  const ready = picked.length > 0 && entries.every((e) => skipped(e) || (e.include !== null && e.direction && e.amount_tiyin && e.at && e.name.trim()));
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy("Сохраняю…");
    setError("");
    try {
      await api("POST", "/payme/payments", {
        items: picked.map(({ name, amount_tiyin, direction, at, timed, kind, another }) => ({ name: name.trim(), amount_tiyin, direction, at, timed, kind, repeat_ok: another })),
      });
      await onSaved();
    } catch (e) {
      setError((e as ApiError).message);
      setBusy("");
    }
  };

  return (
    <div className="overlay">
      <form className="sheet" role="dialog" aria-label="Платежи Payme" onSubmit={submit}>
        <h2><Icon name="wallet" /> Платежи Payme</h2>
        {!entries.length && <p className="hint">Подойдут «История транзакций», открытый платёж и квитанция. Картинки не сохраняются.</p>}
        <label className={entries.length ? "photo second" : "photo primary"} aria-disabled={!!busy}>
          <span>{busy || (entries.length ? "Добавить скриншот" : "Выбрать скриншоты")}</span>
          <input type="file" multiple accept="image/*" disabled={!!busy} onChange={(e) => {
            const files = [...(e.target.files ?? [])].slice(0, 10);
            e.target.value = "";
            if (files.length) void load(files);
          }} />
        </label>
        {error && <p className="error" role="alert">{error}</p>}
        {cut && <p className="tip">Часть платежей видна не целиком. Прокрутите историю и добавьте ещё скриншот.</p>}
        {entries.map((e, i) => (
          <div key={i} className={skipped(e) ? "order off" : "order"}>
            <div className="row">
              <span>{e.name}<small>{[e.at && showDay(e.at), e.timed && e.at?.slice(11, 16), e.kind].filter(Boolean).join(" · ")}</small></span>
              <b className={e.direction === "income" ? "plus" : ""}>{e.amount_tiyin ? (e.direction === "income" ? "+" : e.direction ? "−" : "") + money(e.amount_tiyin) : "?"}</b>
            </div>
            {!e.amount_tiyin && <small className="flag">Сумма не прочиталась целиком, введите её</small>}
            {!e.at && <small className="flag">Не вижу даты, укажите её</small>}
            {e.old && !e.another && (
              <p className="tip">Похоже, уже записано {showDay(e.old)}. <button type="button" className="link" onClick={() => change(i, { another: true, include: true })}>Это другой платёж</button></p>
            )}
            {(!e.direction || e.editing) && !skipped(e) && (
              <>
                <small>Доход или расход?</small>
                <div className="pair">
                  <button type="button" aria-pressed={e.direction === "expense"} onClick={() => change(i, { direction: "expense" })}>Расход</button>
                  <button type="button" aria-pressed={e.direction === "income"} onClick={() => change(i, { direction: "income" })}>Доход</button>
                </div>
              </>
            )}
            {e.ask && !(e.old && !e.another) && (
              <>
                <small>Учесть? Это {e.ask}.</small>
                <div className="pair">
                  <button type="button" aria-pressed={e.include === true} onClick={() => change(i, { include: true })}>Да</button>
                  <button type="button" aria-pressed={e.include === false} onClick={() => change(i, { include: false })}>Нет</button>
                </div>
              </>
            )}
            {e.editing && (
              <div className="edit">
                <input aria-label="Название" maxLength={200} value={e.name} onChange={(x) => change(i, { name: x.target.value })} />
                <input aria-label="Сумма" placeholder="Сумма, сум" inputMode="numeric" value={e.amount_tiyin ? groupDigits(String(Math.round(e.amount_tiyin / 100))) : ""} onChange={(x) => change(i, { amount_tiyin: toTiyin(groupDigits(x.target.value)) })} />
                <label className="row">Дата<input type="date" max={today()} value={e.at?.slice(0, 10) ?? ""} onChange={(x) => change(i, x.target.value ? { at: `${x.target.value}T12:00:00`, timed: false } : { at: null })} /></label>
              </div>
            )}
            <div className="row">
              <button type="button" className="link" onClick={() => change(i, { editing: !e.editing })}>{e.editing ? "Готово" : "Исправить"}</button>
              {!e.ask && !(e.old && !e.another) && (
                <button type="button" className="link" onClick={() => change(i, { include: !e.include })}>{e.include ? "Не учитывать" : "Учитывать"}</button>
              )}
            </div>
          </div>
        ))}
        {entries.length > 0 && (
          <>
            <div className="row"><span>Расходы</span><b>{money(sum("expense"))}</b></div>
            <div className="row"><span>Доходы</span><b>{money(sum("income"))}</b></div>
            <button className="primary" disabled={!ready || !!busy}>Сохранить</button>
          </>
        )}
        <button type="button" className="link" onClick={onClose}>Отмена</button>
      </form>
    </div>
  );
}
