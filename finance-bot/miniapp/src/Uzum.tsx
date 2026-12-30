import { type FormEvent, useState } from "react";
import { api, ApiError, groupDigits, money, type Order, shrink, toTiyin, type UzumRead } from "./api";
import { Icon } from "./ui";

type Entry = Order & {
  /** null: ещё не решили, учитывать ли товар. */
  include: boolean | null;
  /** Стоимость за штуку? null: неизвестно. */
  each: boolean | null;
  /** Человек сказал, что это другая покупка. */
  another: boolean;
  day: string;
  editing: boolean;
};

const today = () => new Date(Date.now() + 5 * 3600000).toISOString().slice(0, 10); // Ташкент
const showDay = (day: string) => day.split("-").reverse().join(".");
const same = (a: Order, b: Order) =>
  a.price_tiyin === b.price_tiyin && a.quantity === b.quantity && a.name === b.name && a.details === b.details &&
  (!a.order || !b.order || a.order === b.order);
const total = (e: Entry) => (e.quantity === 1 || e.each === false ? e.price_tiyin : e.each ? e.price_tiyin * e.quantity : null);
const chosen = (e: Entry) => e.include === true && (!e.old || e.another);

export function UzumSheet({ onClose, onSaved }: { onClose: () => void; onSaved: () => Promise<void> }) {
  const [entries, setEntries] = useState<Entry[]>([]);
  const [notes, setNotes] = useState<string[]>([]);
  const [qr, setQr] = useState<string | null>(null);
  const [day, setDay] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const change = (index: number, patch: Partial<Entry>) =>
    setEntries((all) => all.map((e, i) => (i === index ? { ...e, ...patch } : e)));

  const load = async (files: File[]) => {
    setError("");
    let list = entries;
    const told: string[] = [];
    for (const [n, file] of files.entries()) {
      setBusy(files.length > 1 ? `Читаю ${n + 1} из ${files.length}…` : "Читаю…");
      try {
        const pdf = file.type === "application/pdf";
        const read = await api<UzumRead>("POST", "/uzum/read", pdf ? file : await shrink(file));
        for (const item of read.items) {
          const twin = list.find((e) => same(e, item));
          // Скриншоты при прокрутке перекрываются: тот же товар второй раз не берём
          if (twin) list = list.map((e) => (e === twin ? { ...e, day: e.day || (item.day ?? "") } : e));
          else
            list = [...list, { ...item, day: item.day ?? "", include: item.delivered || item.old ? true : null, each: null, another: false, editing: false }];
        }
        if (read.hidden.length) told.push(`В заказе №${read.hidden.join(", №")} товары не раскрыты. Нажмите в Uzum «Показать товары» и добавьте ещё скриншот.`);
        if (read.cut) told.push("Часть товаров видна не целиком. Добавьте скриншот, где они видны полностью.");
        if (read.receipt) {
          const left = [...read.receipt.totals];
          let count = 0;
          const bought = read.receipt.day;
          list = list.map((e) => {
            for (const each of [false, true]) {
              const at = left.indexOf(each ? e.price_tiyin * e.quantity : e.price_tiyin);
              if (at < 0) continue;
              left.splice(at, 1);
              count++;
              return { ...e, day: bought, each: e.quantity > 1 ? each : null };
            }
            return e;
          });
          if (count) setQr(read.receipt.qr);
          told.push(count ? `Дата ${showDay(bought)} взята из чека, совпало товаров: ${count}.` : "Суммы в этом чеке не совпали с товарами из списка.");
        }
      } catch (e) {
        setError((e as ApiError).message);
      }
    }
    setEntries(list);
    setNotes(told);
    setBusy("");
  };

  const picked = entries.filter(chosen);
  const undated = picked.filter((e) => !e.day).length;
  const ready = picked.length > 0 && !entries.some((e) => e.include === null) && picked.every((e) => total(e) && e.name.trim()) && (!undated || day);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy("Сохраняю…");
    setError("");
    try {
      await api("POST", "/uzum/purchases", {
        qr,
        items: picked.map((e) => ({
          name: (e.details ? `${e.name.trim()} (${e.details})` : e.name.trim()).slice(0, 200),
          total_tiyin: total(e),
          quantity: e.quantity,
          day: e.day || day,
          repeat_ok: e.another,
        })),
      });
      await onSaved();
    } catch (e) {
      setError((e as ApiError).message);
      setBusy("");
    }
  };

  return (
    <div className="overlay">
      <form className="sheet" role="dialog" aria-label="Покупки Uzum Market" onSubmit={submit}>
        <h2><Icon name="bag" /> Покупки Uzum Market</h2>
        {!entries.length && <p className="hint">Откройте в Uzum «Мои заказы», раскройте товары и сделайте скриншоты. Картинки не сохраняются.</p>}
        <label className={entries.length ? "photo second" : "photo primary"} aria-disabled={!!busy}>
          <span>{busy || (entries.length ? "Добавить скриншот или чек" : "Выбрать скриншоты")}</span>
          <input type="file" multiple accept="image/*,application/pdf" disabled={!!busy} onChange={(e) => {
            const files = [...(e.target.files ?? [])].slice(0, 10);
            e.target.value = "";
            if (files.length) void load(files);
          }} />
        </label>
        {error && <p className="error" role="alert">{error}</p>}
        {notes.map((n) => <p key={n} className="tip">{n}</p>)}
        {entries.map((e, i) => (
          <div key={i} className={chosen(e) || e.include === null ? "order" : "order off"}>
            <div className="row">
              <span>{e.name}<small>{[e.details, e.quantity > 1 && `${e.quantity} шт.`, e.day && showDay(e.day)].filter(Boolean).join(" · ")}</small></span>
              <b>{money(total(e) ?? e.price_tiyin)}</b>
            </div>
            {e.unsure && <small className="flag">Прочиталось неуверенно, проверьте</small>}
            {e.old && !e.another && (
              <p className="tip">Уже записано {showDay(e.old)}, пропускаю. <button type="button" className="link" onClick={() => change(i, { another: true, include: true })}>Это другая покупка</button></p>
            )}
            {!e.delivered && !(e.old && !e.another) && (
              <>
                <small>Статус: {e.status || "не виден"}. Учесть в расходах?</small>
                <div className="pair">
                  <button type="button" aria-pressed={e.include === true} onClick={() => change(i, { include: true })}>Да</button>
                  <button type="button" aria-pressed={e.include === false} onClick={() => change(i, { include: false })}>Нет</button>
                </div>
              </>
            )}
            {chosen(e) && e.quantity > 1 && (
              <>
                <small>{money(e.price_tiyin)} — это за штуку или за всё?</small>
                <div className="pair">
                  <button type="button" aria-pressed={e.each === true} onClick={() => change(i, { each: true })}>За штуку</button>
                  <button type="button" aria-pressed={e.each === false} onClick={() => change(i, { each: false })}>За всё</button>
                </div>
              </>
            )}
            {e.editing && (
              <div className="edit">
                <input aria-label="Название" maxLength={160} value={e.name} onChange={(x) => change(i, { name: x.target.value })} />
                <input aria-label="Стоимость" inputMode="numeric" value={groupDigits(String(Math.round(e.price_tiyin / 100)))} onChange={(x) => change(i, { price_tiyin: toTiyin(groupDigits(x.target.value)), unsure: false })} />
                <label className="row">Количество<input type="number" min={1} max={999} value={e.quantity} onChange={(x) => change(i, { quantity: Math.max(1, Math.min(999, Math.round(+x.target.value) || 1)), each: null })} /></label>
                <label className="row">Дата<input type="date" max={today()} value={e.day} onChange={(x) => change(i, { day: x.target.value })} /></label>
              </div>
            )}
            <div className="row">
              <button type="button" className="link" onClick={() => change(i, { editing: !e.editing })}>{e.editing ? "Готово" : "Исправить"}</button>
              {e.delivered && !(e.old && !e.another) && (
                <button type="button" className="link" onClick={() => change(i, { include: !e.include })}>{e.include ? "Не учитывать" : "Учитывать"}</button>
              )}
            </div>
          </div>
        ))}
        {undated > 0 && (
          <label className="row">
            <span>Когда купили?<small>Даты нет у товаров: {undated}</small></span>
            <input type="date" required max={today()} value={day} onChange={(e) => setDay(e.target.value)} />
          </label>
        )}
        {entries.length > 0 && (
          <>
            <div className="row"><span>Итого, товаров: {picked.length}</span><b>{money(picked.reduce((sum, e) => sum + (total(e) ?? 0), 0))}</b></div>
            <button className="primary" disabled={!ready || !!busy}>Сохранить</button>
          </>
        )}
        <button type="button" className="link" onClick={onClose}>Отмена</button>
      </form>
    </div>
  );
}
