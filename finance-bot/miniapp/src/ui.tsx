import type { ReactNode } from "react";
import type { Month, Tx } from "./api";

export function Bar({ percent }: { percent: number }) {
  const level = percent >= 100 ? "over" : percent >= 80 ? "near" : "";
  return (
    <div className="bar">
      <i className={level} style={{ width: `${Math.min(percent, 100)}%` }} />
    </div>
  );
}

export function Row({ left, right }: { left: ReactNode; right: ReactNode }) {
  return (
    <div className="row">
      <span>{left}</span>
      <b>{right}</b>
    </div>
  );
}

/** Откуда пришла запись. */
export function Mark({ source }: { source: string }) {
  if (source === "uzum_market") return <em className="uzum-mark">Uzum</em>;
  if (source === "payme") return <em className="uzum-mark payme">Payme</em>;
  return null;
}

export const titleOf = (data: Month, t: Tx) => (t.direction === "income" ? "Доход" : data.all_categories[t.category]);

/** Простые линейные значки, 24×24. */
const ICONS = {
  home: "M4 11l8-7 8 7v9h-5v-6H9v6H4z",
  list: "M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01",
  chart: "M5 20V11M12 20V4M19 20v-6",
  tag: "M4 4h8l8 8-8 8-8-8zM8.5 8.5h.01",
  gear: "M4 7h9M17 7h3M4 17h3M11 17h9M13 7a2 2 0 104 0 2 2 0 10-4 0M7 17a2 2 0 104 0 2 2 0 10-4 0",
  up: "M7 17L17 7M9 7h8v8",
  down: "M12 5v14M6 13l6 6 6-6",
  wallet: "M4 7h14a2 2 0 012 2v9a2 2 0 01-2 2H6a2 2 0 01-2-2zM4 7l11-3v3M16 13.5h.01",
  cup: "M8 4h8v6a4 4 0 01-8 0zM8 6H5a3 3 0 003 4M16 6h3a3 3 0 01-3 4M12 14v4M8 20h8",
  target: "M12 3a9 9 0 100 18 9 9 0 000-18M12 8a4 4 0 100 8 4 4 0 000-8M12 12h.01",
  camera: "M4 8h4l2-3h4l2 3h4v11H4zM12 10a3.5 3.5 0 100 7 3.5 3.5 0 000-7",
  qr: "M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h2v2M20 14v6h-6",
  check: "M5 12.5l4.5 4.5L19 7.5",
  plus: "M12 5v14M5 12h14",
  bag: "M5 8h14l-1 12H6zM9 8V7a3 3 0 016 0v1",
} as const;
export type IconName = keyof typeof ICONS;

export function Icon({ name }: { name: IconName }) {
  return (
    <svg className="icon" viewBox="0 0 24 24" aria-hidden="true">
      <path d={ICONS[name]} />
    </svg>
  );
}
