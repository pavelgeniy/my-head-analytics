"""Расчёт показателей для дашборда."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import settings
from .models import AdStat, Lead, PageView

# Какие типы заявок считаем «настоящими» лидами (клик по телефону — отдельная метрика)
LEAD_KINDS_COUNTED = {"form", "booking", "manual", "api"}
CONTACT_KINDS = {"call_click", "messenger_click"}


def tz() -> ZoneInfo:
    return ZoneInfo(settings.timezone)


def local_date(dt_utc: datetime) -> date:
    return dt_utc.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz()).date()


def utc_bounds(start: date, end: date) -> tuple[datetime, datetime]:
    """Границы периода в местном времени → UTC (наивное) для фильтра по created_at."""
    z = tz()
    a = datetime.combine(start, time.min, z).astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
    b = datetime.combine(end + timedelta(days=1), time.min, z).astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
    return a, b


def div(a: float, b: float) -> float | None:
    return a / b if b else None


@dataclass
class Totals:
    spend: float = 0
    clicks: int = 0
    impressions: int = 0
    google_conversions: float = 0
    leads: int = 0  # все заявки (формы, брони, вручную, API)
    google_leads: int = 0  # заявки из Google Ads
    contacts: int = 0  # клики по телефону и мессенджерам
    google_contacts: int = 0
    qualified: int = 0
    sales: int = 0
    revenue: float = 0
    google_sales: int = 0
    google_revenue: float = 0
    visitors: int = 0
    pageviews: int = 0

    @property
    def ctr(self):
        return div(self.clicks * 100, self.impressions)

    @property
    def cpc(self):
        return div(self.spend, self.clicks)

    @property
    def cpl(self):
        return div(self.spend, self.google_leads)

    @property
    def cost_per_sale(self):
        return div(self.spend, self.google_sales)

    @property
    def roas(self):
        return div(self.google_revenue, self.spend)

    @property
    def conv_rate(self):
        return div(self.google_leads * 100, self.clicks)


@dataclass
class Row:
    key: str
    name: str
    spend: float = 0
    clicks: int = 0
    impressions: int = 0
    leads: int = 0
    contacts: int = 0
    sales: int = 0
    revenue: float = 0

    @property
    def ctr(self):
        return div(self.clicks * 100, self.impressions)

    @property
    def cpc(self):
        return div(self.spend, self.clicks)

    @property
    def cpl(self):
        return div(self.spend, self.leads)

    @property
    def roas(self):
        return div(self.revenue, self.spend)

    @property
    def conv_rate(self):
        return div(self.leads * 100, self.clicks)


@dataclass
class Report:
    start: date
    end: date
    totals: Totals
    prev: Totals
    daily: list[dict] = field(default_factory=list)
    campaigns: list[Row] = field(default_factory=list)
    channels: list[Row] = field(default_factory=list)
    keywords: list[Row] = field(default_factory=list)


def _leads(session: Session, project_id: int, start: date, end: date) -> list[Lead]:
    a, b = utc_bounds(start, end)
    return list(
        session.scalars(
            select(Lead).where(Lead.project_id == project_id, Lead.created_at >= a, Lead.created_at < b)
        )
    )


def totals(session: Session, project_id: int, start: date, end: date) -> Totals:
    t = Totals()
    row = session.execute(
        select(
            func.coalesce(func.sum(AdStat.cost), 0),
            func.coalesce(func.sum(AdStat.clicks), 0),
            func.coalesce(func.sum(AdStat.impressions), 0),
            func.coalesce(func.sum(AdStat.conversions), 0),
        ).where(AdStat.project_id == project_id, AdStat.date >= start, AdStat.date <= end)
    ).one()
    t.spend, t.clicks, t.impressions, t.google_conversions = float(row[0]), int(row[1]), int(row[2]), float(row[3])
    for lead in _leads(session, project_id, start, end):
        g = lead.channel == "google_ads"
        if lead.kind in CONTACT_KINDS:
            t.contacts += 1
            t.google_contacts += g
            continue
        t.leads += 1
        t.google_leads += g
        if lead.status in ("qualified", "sale"):
            t.qualified += 1
        if lead.status == "sale":
            t.sales += 1
            t.revenue += lead.value or 0
            if g:
                t.google_sales += 1
                t.google_revenue += lead.value or 0
    a, b = utc_bounds(start, end)
    pv = session.execute(
        select(func.count(PageView.id), func.count(func.distinct(PageView.visitor_id))).where(
            PageView.project_id == project_id, PageView.ts >= a, PageView.ts < b
        )
    ).one()
    t.pageviews, t.visitors = int(pv[0]), int(pv[1])
    return t


def build_report(session: Session, project_id: int, start: date, end: date) -> Report:
    length = (end - start).days + 1
    prev_end = start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=length - 1)
    rep = Report(
        start=start,
        end=end,
        totals=totals(session, project_id, start, end),
        prev=totals(session, project_id, prev_start, prev_end),
    )

    # По дням
    daily = {start + timedelta(days=i): {"spend": 0.0, "clicks": 0, "leads": 0, "google_leads": 0, "sales": 0}
             for i in range(length)}
    for d, cost, clicks in session.execute(
        select(AdStat.date, func.sum(AdStat.cost), func.sum(AdStat.clicks))
        .where(AdStat.project_id == project_id, AdStat.date >= start, AdStat.date <= end)
        .group_by(AdStat.date)
    ):
        if d in daily:
            daily[d]["spend"] = float(cost or 0)
            daily[d]["clicks"] = int(clicks or 0)

    # По кампаниям
    camps: dict[str, Row] = {}
    for cid, name, cost, clicks, impr in session.execute(
        select(
            AdStat.campaign_id,
            func.max(AdStat.campaign_name),
            func.sum(AdStat.cost),
            func.sum(AdStat.clicks),
            func.sum(AdStat.impressions),
        )
        .where(AdStat.project_id == project_id, AdStat.date >= start, AdStat.date <= end)
        .group_by(AdStat.campaign_id)
    ):
        camps[cid] = Row(key=cid, name=name or cid, spend=float(cost or 0), clicks=int(clicks or 0),
                         impressions=int(impr or 0))

    channels: dict[str, Row] = {}
    keywords: dict[str, Row] = {}
    from .attribution import CHANNEL_NAMES

    for lead in _leads(session, project_id, start, end):
        contact = lead.kind in CONTACT_KINDS
        ld = local_date(lead.created_at)
        if ld in daily and not contact:
            daily[ld]["leads"] += 1
            if lead.channel == "google_ads":
                daily[ld]["google_leads"] += 1
            if lead.status == "sale":
                daily[ld]["sales"] += 1
        ch = channels.setdefault(lead.channel, Row(key=lead.channel, name=CHANNEL_NAMES.get(lead.channel, lead.channel)))
        targets = [ch]
        if lead.channel == "google_ads":
            key = lead.campaign_id or "_unknown"
            if key not in camps:
                camps[key] = Row(key=key, name=lead.campaign_name or "Кампания не определена")
            targets.append(camps[key])
            kw = (lead.keyword or lead.utm_term or "").strip().lower()
            if kw:
                targets.append(keywords.setdefault(kw, Row(key=kw, name=kw)))
        for r in targets:
            if contact:
                r.contacts += 1
            else:
                r.leads += 1
                if lead.status == "sale":
                    r.sales += 1
                    r.revenue += lead.value or 0

    google_row = channels.get("google_ads")
    if google_row:
        google_row.spend, google_row.clicks, google_row.impressions = rep.totals.spend, rep.totals.clicks, rep.totals.impressions
    rep.daily = [{"date": d.isoformat(), **v} for d, v in sorted(daily.items())]
    rep.campaigns = sorted(camps.values(), key=lambda r: (-r.spend, -r.leads))
    rep.channels = sorted(channels.values(), key=lambda r: -(r.leads + r.contacts))
    rep.keywords = sorted(keywords.values(), key=lambda r: -r.leads)[:30]
    return rep


def change_pct(cur: float | None, prev: float | None) -> float | None:
    if cur is None or prev in (None, 0):
        return None
    return (cur - prev) / prev * 100
