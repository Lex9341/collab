import { createRoot } from "react-dom/client";
import App from "./App";
import { tg } from "./api";
import "./style.css";

tg?.ready();
tg?.expand();
// Полосы Telegram вокруг приложения того же цвета, что и фон
if (tg?.isVersionAtLeast("6.9")) {
  tg.setHeaderColor("#0b0d17");
  tg.setBackgroundColor("#0b0d17");
}
if (tg?.isVersionAtLeast("7.10")) tg.setBottomBarColor("#14162a");
createRoot(document.getElementById("root")!).render(<App />);
