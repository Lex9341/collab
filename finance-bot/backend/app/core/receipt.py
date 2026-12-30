"""QR фискального чека. В нём есть касса, номер, дата и подпись, но нет суммы."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlencode, urlsplit
from zoneinfo import ZoneInfo

from app.db.models import utcnow

HOST = "ofd.soliq.uz"
_TASHKENT = ZoneInfo("Asia/Tashkent")


@dataclass
class ReceiptQr:
    fiscal_key: str
    url: str
    happened_at: datetime | None  # UTC; None, если дату прочитать не удалось

    @property
    def number(self) -> str:
        return self.fiscal_key.split(":")[1]

    @property
    def same_receipt(self) -> str:
        """Номер и время до секунды. В скачанном PDF нет кода проверки, поэтому сравниваем по ним."""
        return ":" + ":".join(self.fiscal_key.split(":")[1:3]) + ":"


def parse_qr(text: str) -> ReceiptQr | None:
    """Принимаем только https и точный адрес налоговой. Сервер ссылку не открывает."""
    try:
        link = urlsplit(text.strip())
        if (link.scheme != "https" or link.netloc.lower() != HOST
                or link.path.rstrip("/") not in ("/check", "/epi")):
            return None
        params = {k: v[0] for k, v in parse_qs(link.query).items()}
    except ValueError:
        return None
    values = {k: params[k] for k in ("t", "r", "c", "s") if k in params}
    if not {"t", "r", "c"} <= values.keys():
        return None
    if not all(re.fullmatch(r"[A-Za-z0-9]{1,40}", v) for v in values.values()):
        return None
    return ReceiptQr(
        fiscal_key=":".join(values.get(k, "") for k in ("t", "r", "c", "s")).upper(),
        url=f"https://{HOST}{link.path.rstrip('/')}?{urlencode(values)}",
        happened_at=_parse_date(values["c"]),
    )


def _parse_date(text: str) -> datetime | None:
    if not re.fullmatch(r"\d{14}", text):
        return None
    try:
        local = datetime.strptime(text, "%Y%m%d%H%M%S").replace(tzinfo=_TASHKENT)
    except ValueError:
        return None
    moment = local.astimezone(UTC).replace(tzinfo=None)
    now = utcnow()
    return moment if now - timedelta(days=3650) < moment < now + timedelta(days=1) else None
