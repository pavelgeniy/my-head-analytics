"""Таблицы базы данных."""
import secrets
from datetime import date, datetime, timezone

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Index,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Project(Base):
    """Один проект = один бизнес/сайт со своими рекламными кабинетами."""

    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    domain: Mapped[str] = mapped_column(String(200), default="")
    currency: Mapped[str] = mapped_column(String(8), default="UAH")
    public_key: Mapped[str] = mapped_column(String(64), unique=True, default=lambda: "pk_" + secrets.token_hex(12))
    secret_key: Mapped[str] = mapped_column(String(64), unique=True, default=lambda: "sk_" + secrets.token_hex(24))
    # Алерт: расход за день без единой заявки из Google Ads (0 = выключено)
    alert_min_spend: Mapped[float] = mapped_column(Float, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    ad_accounts: Mapped[list["AdAccount"]] = relationship(back_populates="project", cascade="all, delete-orphan")


class GoogleConnection(Base):
    """Google-аккаунт, через который мы читаем Google Ads (OAuth, только чтение статистики)."""

    __tablename__ = "google_connections"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(200), default="")
    refresh_token: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AdAccount(Base):
    __tablename__ = "ad_accounts"
    __table_args__ = (UniqueConstraint("project_id", "platform", "customer_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    platform: Mapped[str] = mapped_column(String(32), default="google_ads")
    customer_id: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(200), default="")
    currency: Mapped[str] = mapped_column(String(8), default="")
    connection_id: Mapped[int | None] = mapped_column(ForeignKey("google_connections.id", ondelete="SET NULL"))
    login_customer_id: Mapped[str] = mapped_column(String(32), default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    backfilled: Mapped[bool] = mapped_column(Boolean, default=False)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_error: Mapped[str] = mapped_column(Text, default="")

    project: Mapped[Project] = relationship(back_populates="ad_accounts")
    connection: Mapped[GoogleConnection | None] = relationship()


class AdStat(Base):
    """Статистика рекламы по дням и кампаниям."""

    __tablename__ = "ad_stats"
    __table_args__ = (
        UniqueConstraint("ad_account_id", "date", "campaign_id"),
        Index("ix_ad_stats_project_date", "project_id", "date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    ad_account_id: Mapped[int] = mapped_column(ForeignKey("ad_accounts.id", ondelete="CASCADE"))
    date: Mapped[date] = mapped_column(Date)
    campaign_id: Mapped[str] = mapped_column(String(32))
    campaign_name: Mapped[str] = mapped_column(String(300), default="")
    impressions: Mapped[int] = mapped_column(Integer, default=0)
    clicks: Mapped[int] = mapped_column(Integer, default=0)
    cost: Mapped[float] = mapped_column(Float, default=0)
    conversions: Mapped[float] = mapped_column(Float, default=0)


class GclidMap(Base):
    """Какой gclid к какой кампании относится (из отчёта click_view Google Ads)."""

    __tablename__ = "gclid_map"

    gclid: Mapped[str] = mapped_column(String(200), primary_key=True)
    ad_account_id: Mapped[int] = mapped_column(ForeignKey("ad_accounts.id", ondelete="CASCADE"))
    campaign_id: Mapped[str] = mapped_column(String(32))
    ad_group_id: Mapped[str] = mapped_column(String(32), default="")
    keyword: Mapped[str] = mapped_column(String(300), default="")
    date: Mapped[date] = mapped_column(Date)


class Visitor(Base):
    """Посетитель сайта: первое и последнее (не прямое) касание."""

    __tablename__ = "visitors"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    first_seen: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    pageviews: Mapped[int] = mapped_column(Integer, default=0)
    first_touch: Mapped[str] = mapped_column(Text, default="{}")  # JSON
    last_touch: Mapped[str] = mapped_column(Text, default="{}")  # JSON


class PageView(Base):
    __tablename__ = "pageviews"
    __table_args__ = (Index("ix_pageviews_project_ts", "project_id", "ts"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    visitor_id: Mapped[str] = mapped_column(String(64))
    ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    url: Mapped[str] = mapped_column(Text, default="")
    referrer: Mapped[str] = mapped_column(Text, default="")
    channel: Mapped[str] = mapped_column(String(32), default="direct")
    gclid: Mapped[str] = mapped_column(String(200), default="")


LEAD_STATUSES = {
    "new": "Новая",
    "qualified": "Целевая",
    "sale": "Продажа",
    "rejected": "Отказ",
}

LEAD_KINDS = {
    "form": "Заявка с формы",
    "booking": "Бронирование",
    "call_click": "Клик по телефону",
    "messenger_click": "Клик в мессенджер",
    "manual": "Добавлена вручную",
    "api": "Из системы (API)",
}


class Lead(Base):
    __tablename__ = "leads"
    __table_args__ = (
        UniqueConstraint("project_id", "external_id"),
        Index("ix_leads_project_created", "project_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    visitor_id: Mapped[str] = mapped_column(String(64), default="")
    external_id: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    kind: Mapped[str] = mapped_column(String(32), default="form")
    name: Mapped[str] = mapped_column(String(200), default="")
    phone: Mapped[str] = mapped_column(String(64), default="")
    email: Mapped[str] = mapped_column(String(200), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    page_url: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="new")
    value: Mapped[float] = mapped_column(Float, default=0)  # сумма продажи
    sale_at: Mapped[datetime | None] = mapped_column(DateTime)

    # Откуда пришёл (касание, на которое записываем заявку)
    source: Mapped[str] = mapped_column(String(200), default="")
    medium: Mapped[str] = mapped_column(String(200), default="")
    utm_campaign: Mapped[str] = mapped_column(String(300), default="")
    utm_term: Mapped[str] = mapped_column(String(300), default="")
    utm_content: Mapped[str] = mapped_column(String(300), default="")
    gclid: Mapped[str] = mapped_column(String(200), default="")
    referrer: Mapped[str] = mapped_column(Text, default="")
    landing_url: Mapped[str] = mapped_column(Text, default="")

    # Результат атрибуции
    channel: Mapped[str] = mapped_column(String(32), default="direct")
    ad_account_id: Mapped[int | None] = mapped_column(ForeignKey("ad_accounts.id", ondelete="SET NULL"))
    campaign_id: Mapped[str] = mapped_column(String(32), default="")
    campaign_name: Mapped[str] = mapped_column(String(300), default="")
    keyword: Mapped[str] = mapped_column(String(300), default="")
