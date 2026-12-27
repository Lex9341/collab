export type Verdict = "need" | "cheaper" | "waste";
export type Item = { name: string; total_tiyin: number };
export type Tx = {
  id: number;
  merchant: string;
  amount_tiyin: number;
  category: string;
  verdict: Verdict | null;
  items: Item[];
  happened_at: string;
};
export type Month = {
  year: number;
  month: number;
  total_tiyin: number;
  previous_tiyin: number;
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
  enough_history: boolean;
};

export type Receipt = {
  qr: string | null;
  url: string | null;
  happened_at: string | null;
  shop?: string;
  total_tiyin?: number | null;
  items?: Item[];
  matches?: boolean;
};

type TelegramApp = {
  platform: string;
  isVersionAtLeast(version: string): boolean;
  showScanQrPopup(params: { text: string }, callback: (text: string) => boolean): void;
  openLink(url: string): void;
  initData: string;
  ready(): void;
  expand(): void;
  showConfirm(text: string, callback: (ok: boolean) => void): void;
};
export const tg = (window as unknown as { Telegram?: { WebApp: TelegramApp } }).Telegram?.WebApp;

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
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
    throw new ApiError(response.status, typeof detail === "string" ? detail : "Не получилось");
  }
  return response.status === 204 ? (undefined as T) : response.json();
}

export const money = (tiyin: number) =>
  (tiyin / 100).toLocaleString("ru-RU", { maximumFractionDigits: 2 }) + " сум";

/** «25 000» -> 2500000 тийин. 0, если суммы нет. */
export const toTiyin = (text: string) => Number(text.replace(/\D/g, "")) * 100;

export const groupDigits = (text: string) =>
  text
    .replace(/\D/g, "")
    .slice(0, 10)
    .replace(/\B(?=(\d{3})+$)/g, " ");

/** Уменьшаем фото перед отправкой: мобильный интернет медленный. */
export async function shrink(file: File): Promise<Blob> {
  try {
    const bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
    const scale = Math.min(1, 2400 / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(bitmap.width * scale);
    canvas.height = Math.round(bitmap.height * scale);
    canvas.getContext("2d")!.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise<Blob | null>((done) => canvas.toBlob(done, "image/jpeg", 0.85));
    return blob ?? file;
  } catch {
    return file;
  }
}
