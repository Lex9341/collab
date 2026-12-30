from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    bot_token: str = ""
    database_url: str = "sqlite:///finance.db"
    miniapp_url: str = ""
    # Путь к cloudflared: временный https-адрес, если своего домена (MINIAPP_URL) нет
    cloudflared: str = ""
    # Туннель держит отдельная служба (python -m app.tunnel), бот берёт адрес из файла
    tunnel_service: bool = False
    address_file: Path = ROOT / "backend" / "app_address.txt"
    port: int = 8000
    photos_dir: Path = ROOT / "backend" / "photos"  # фото чеков, в git не попадают
    copies_dir: Path = ROOT.with_name(ROOT.name + "-copies")  # ежедневные копии базы и фото
    copies_keep: int = 30
    app_url: str = ""  # действующий адрес, бот заполняет сам
    init_data_max_age: int = 24 * 3600
    requests_per_minute: int = 60

    # Стартовые числа правил из README, раздел 5
    small_max_tiyin: int = 50_000 * 100
    small_min_count: int = 8
    spike_percent: int = 30

    tip_min_tiyin: int = 20_000 * 100  # меньший рост категории в советах не упоминаем

    # Необычно большая трата: во столько раз больше обычной в своей категории
    big_times: int = 3
    big_min_tiyin: int = 100_000 * 100
    big_min_count: int = 5  # меньше прошлых трат — сравнивать не с чем
    big_days: int = 90


settings = Settings()
