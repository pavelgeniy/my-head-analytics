"""Настройки приложения. Всё читается из переменных окружения (файл .env)."""
import os
from dataclasses import dataclass, field


def _bool(name: str, default: bool) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    database_url: str = field(default_factory=lambda: os.getenv("DATABASE_URL", "sqlite:///./analytics.db"))
    secret_key: str = field(default_factory=lambda: os.getenv("SECRET_KEY", "change-me"))
    admin_password: str = field(default_factory=lambda: os.getenv("ADMIN_PASSWORD", ""))
    base_url: str = field(default_factory=lambda: os.getenv("BASE_URL", "http://localhost:8000").rstrip("/"))
    timezone: str = field(default_factory=lambda: os.getenv("TIMEZONE", "Europe/Kyiv"))

    google_client_id: str = field(default_factory=lambda: os.getenv("GOOGLE_CLIENT_ID", ""))
    google_client_secret: str = field(default_factory=lambda: os.getenv("GOOGLE_CLIENT_SECRET", ""))
    google_ads_developer_token: str = field(default_factory=lambda: os.getenv("GOOGLE_ADS_DEVELOPER_TOKEN", ""))
    google_ads_login_customer_id: str = field(
        default_factory=lambda: os.getenv("GOOGLE_ADS_LOGIN_CUSTOMER_ID", "").replace("-", "")
    )
    google_ads_api_version: str = field(default_factory=lambda: os.getenv("GOOGLE_ADS_API_VERSION", "v21"))
    backfill_days: int = field(default_factory=lambda: int(os.getenv("BACKFILL_DAYS", "730")))
    refresh_days: int = field(default_factory=lambda: int(os.getenv("REFRESH_DAYS", "7")))

    telegram_bot_token: str = field(default_factory=lambda: os.getenv("TELEGRAM_BOT_TOKEN", ""))
    telegram_chat_id: str = field(default_factory=lambda: os.getenv("TELEGRAM_CHAT_ID", ""))

    scheduler_enabled: bool = field(default_factory=lambda: _bool("SCHEDULER_ENABLED", True))
    sync_interval_hours: int = field(default_factory=lambda: int(os.getenv("SYNC_INTERVAL_HOURS", "3")))
    daily_report_hour: int = field(default_factory=lambda: int(os.getenv("DAILY_REPORT_HOUR", "9")))


settings = Settings()
