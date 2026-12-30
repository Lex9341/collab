export type Verdict = "need" | "cheaper" | "waste";
export type Item = {
  name: string;
  total_tiyin: number;
  quantity: number;
  discount_tiyin?: number;
  /** Есть только у сохранённых покупок. */
  unit_tiyin?: number;
  search_url?: string;
  uzum?: { title: string; url: string; price_tiyin: number; checked_at: string; cheaper_tiyin: number } | null;
};
export type Tx = {
  id: number;
  merchant: string;
  amount_tiyin: number;
  category: string;
  direction: "expense" | "income";
  source: string;
  verdict: Verdict | null;
  /** repeat — повтор за день, big — необычно большая трата. */
  flags: ("repeat" | "big")[];
  items: Item[];
  happened_at: string;
};
export type Month = {
  year: number;
  month: number;
  total_tiyin: number;
  previous_tiyin: number;
  income_tiyin: number;
  previous_income_tiyin: number;
  waste_tiyin: number;
  saving_tiyin: number;
  categories: { code: string; title: string; amount_tiyin: number; previous_tiyin: number }[];
  findings: { kind: string; text: string; saving_tiyin: number }[];
  limits: {
    category: string;
    title: string;
    limit_tiyin: number;
    spent_tiyin: number;
    percent: number;
  }[];
  transactions: Tx[];
  all_categories: Record<string, string>;
  /** Доходы минус расходы за всё время. null, если доходов ещё нет. */
  saved_tiyin: number | null;
  days: { day: number; income_tiyin: number; expense_tiyin: number }[];
  /** true: прошлый месяц взят только за столько же дней. */
  same_days: boolean;
  before_income_tiyin: number;
  before_expense_tiyin: number;
  enough_history: boolean;
  /** Сколько можно потратить сегодня. null, если нет лимита на весь месяц. */
  budget: { limit_tiyin: number; left_tiyin: number; days_left: number; norm_tiyin: number; today_tiyin: number; can_tiyin: number } | null;
  /** Когда сделана последняя копия базы. */
  copied_at: string | null;
  goal: { title: string; goal_tiyin: number; saved_tiyin: number | null; percent: number; left_tiyin: number } | null;
};

export type Period = "day" | "week" | "month";
export type Report = {
  start: string;
  end: string;
  before_start: string;
  before_end: string;
  income_tiyin: number;
  expense_tiyin: number;
  balance_tiyin: number | null;
  before_income_tiyin: number;
  before_expense_tiyin: number;
  has_before: boolean;
  categories: { code: string; title: string; amount_tiyin: number; previous_tiyin: number }[];
  empty: boolean;
  tips: string[];
};

export type ReceiptItem = {
  name: string;
  /** За всё количество, скидка вычтена. 0: цены не видно. */
  total_tiyin: number;
  quantity: number;
  discount_tiyin: number;
  doubt: "" | "price" | "quantity" | "computed";
};
/** Чек целиком: прочитанный, но не сохранённый (draft), или сохранённый (id). */
export type Receipt = {
  shop: string;
  total_tiyin: number;
  discount_tiyin: number;
  payment: "" | "card" | "cash" | "mixed";
  happened_at: string | null;
  /** false: на чеке виден только день. */
  timed: boolean;
  category: string;
  items: ReceiptItem[];
  /** Прочитано неуверенно: shop, day, total, discount. */
  doubts: string[];
  qr: string | null;
  url: string | null;
  number: string | null;
  draft?: number;
  id?: number;
  photo?: string | null;
};

/** То, что прочиталось со скриншота Uzum. */
export type Order = {
  name: string;
  details: string;
  price_tiyin: number;
  quantity: number;
  status: string;
  delivered: boolean;
  day: string | null;
  order: string;
  unsure: boolean;
  /** Дата похожей записи, которая уже есть. */
  old: string | null;
};
export type UzumRead = {
  items: Order[];
  hidden: string[];
  cut: number;
  receipt: { day: string; totals: number[]; qr: string | null } | null;
};

export type Payment = {
  name: string;
  /** 0: сумма не прочиталась. */
  amount_tiyin: number;
  direction: "expense" | "income" | null;
  /** Местное время без пояса, например 2026-12-29T13:55:00. */
  at: string | null;
  timed: boolean;
  kind: string;
  /** Почему нельзя записать без вопроса. Пусто, если можно. */
  ask: string;
  old: string | null;
};

type TelegramApp = {
  platform: string;
  isVersionAtLeast(version: string): boolean;
  showScanQrPopup(params: { text: string }, callback: (text: string) => boolean): void;
  openLink(url: string): void;
  initData: string;
  initDataUnsafe?: { user?: { first_name?: string } };
  setHeaderColor(color: string): void;
  setBackgroundColor(color: string): void;
  setBottomBarColor(color: string): void;
  ready(): void;
  expand(): void;
  showConfirm(text: string, callback: (ok: boolean) => void): void;
};
export const tg = (window as unknown as { Telegram?: { WebApp: TelegramApp } }).Telegram?.WebApp;

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    /** Такой чек уже сохранён. draft есть, если к нему можно добавить присланное фото. */
    public same?: { id: number; draft: number | null },
  ) {
    super(message);
  }
}

export async function api<T = void>(method: string, path: string, body?: unknown): Promise<T> {
  let response: Response;
  try {
    response = await fetch("/api" + path, {
      method,
      headers: {
        Authorization: "tma " + (tg?.initData ?? ""),
        ...(body && !(body instanceof Blob) ? { "Content-Type": "application/json" } : {}),
      },
      body: body instanceof Blob ? body : body ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new ApiError(0, "Нет связи с сервером");
  }
  if (!response.ok) {
    const detail = (await response.json().catch(() => null))?.detail;
    if (typeof detail?.text === "string") throw new ApiError(response.status, detail.text, detail);
    throw new ApiError(response.status, typeof detail === "string" ? detail : "Не получилось");
  }
  return response.status === 204 ? (undefined as T) : response.json();
}

/** Фото чека: сервер отдаёт его только хозяину, поэтому обычная ссылка не подойдёт. */
export async function loadPhoto(path: string): Promise<Blob> {
  const response = await fetch("/api" + path, { headers: { Authorization: "tma " + (tg?.initData ?? "") } }).catch(() => null);
  if (!response?.ok) throw new ApiError(response?.status ?? 0, response?.status === 404 ? "Фото к этому чеку нет" : "Фото не загрузилось");
  return response.blob();
}

/** Вопрос перед изменением или удалением. */
export const ask = (text: string) =>
  new Promise<boolean>((done) =>
    tg?.isVersionAtLeast("6.2") ? tg.showConfirm(text.slice(0, 250), done) : done(window.confirm(text)),
  );

export const money = (tiyin: number) =>
  (tiyin / 100).toLocaleString("ru-RU", { maximumFractionDigits: 2 }) + " сум";

/** Коротко для графика: 1,5 млн, 300 тыс. */
export const shortMoney = (tiyin: number) => {
  const sums = tiyin / 100;
  const [value, unit] = sums >= 1e9 ? [sums / 1e9, " млрд"] : sums >= 1e6 ? [sums / 1e6, " млн"] : sums >= 1e3 ? [sums / 1e3, " тыс"] : [sums, ""];
  return value.toLocaleString("ru-RU", { maximumFractionDigits: 1 }) + unit;
};

/** «25 000» -> 2500000 тийин. 0, если суммы нет. */
export const toTiyin = (text: string) => Number(text.replace(/\D/g, "")) * 100;

export const groupDigits = (text: string) =>
  text
    .replace(/\D/g, "")
    .slice(0, 10)
    .replace(/\B(?=(\d{3})+$)/g, " ");

/** Слегка уменьшаем фото. Сильнее нельзя: на длинном чеке буквы станут нечитаемыми. */
export async function shrink(file: File): Promise<Blob> {
  try {
    const bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
    const scale = Math.min(1, 4000 / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(bitmap.width * scale);
    canvas.height = Math.round(bitmap.height * scale);
    canvas.getContext("2d")!.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise<Blob | null>((done) => canvas.toBlob(done, "image/jpeg", 0.9));
    return blob ?? file;
  } catch {
    return file;
  }
}
