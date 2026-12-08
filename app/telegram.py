"""Отчёты и алерты в Telegram."""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .models import Project
from .reports import totals, tz

log = logging.getLogger(__name__)


def fmt_money(v: float | None, cur: str = "") -> str:
    if v is None:
        return "—"
    return f"{v:,.0f}".replace(",", " ") + (f" {cur}" if cur else "")


def project_digest(session: Session, project: Project, day: date) -> tuple[str, list[str]]:
    """Текст отчёта за день и список алертов."""
    t = totals(session, project.id, day, day)
    week = totals(session, project.id, day - timedelta(days=7), day - timedelta(days=1))
    cur = project.currency
    lines = [
        f"<b>{project.name}</b> — {day.strftime('%d.%m.%Y')}",
        f"Расход Google Ads: {fmt_money(t.spend, cur)}",
        f"Клики: {t.clicks}",
        f"Заявки всего: {t.leads} (из Google Ads: {t.google_leads})",
        f"Звонки и мессенджеры: {t.contacts}",
        f"Цена заявки: {fmt_money(t.cpl, cur)}",
    ]
    if t.sales:
        lines.append(f"Продажи: {t.sales} на {fmt_money(t.revenue, cur)}")
    alerts = []
    if project.alert_min_spend and t.spend >= project.alert_min_spend and t.google_leads == 0:
        alerts.append(f"⚠️ {project.name}: потрачено {fmt_money(t.spend, cur)}, а заявок из Google Ads нет")
    avg_cpl = week.cpl
    if t.cpl and avg_cpl and t.cpl > avg_cpl * 1.5 and t.google_leads >= 2:
        alerts.append(
            f"⚠️ {project.name}: цена заявки {fmt_money(t.cpl, cur)}, это на "
            f"{(t.cpl / avg_cpl - 1) * 100:.0f}% выше среднего за неделю ({fmt_money(avg_cpl, cur)})"
        )
    return "\n".join(lines), alerts


def send(text: str, client: httpx.Client | None = None) -> bool:
    if not (settings.telegram_bot_token and settings.telegram_chat_id):
        log.info("Telegram не настроен, сообщение пропущено")
        return False
    client = client or httpx.Client(timeout=20)
    resp = client.post(
        f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage",
        json={"chat_id": settings.telegram_chat_id, "text": text, "parse_mode": "HTML",
              "disable_web_page_preview": True},
    )
    if resp.status_code != 200:
        log.warning("Telegram: %s", resp.text[:300])
        return False
    return True


def daily_report(session: Session, day: date | None = None, client: httpx.Client | None = None) -> str:
    day = day or (datetime.now(tz()).date() - timedelta(days=1))
    parts, alerts = [], []
    for project in session.scalars(select(Project).order_by(Project.name)):
        text, a = project_digest(session, project, day)
        parts.append(text)
        alerts.extend(a)
    if not parts:
        return ""
    message = "📊 Отчёт за вчера\n\n" + "\n\n".join(parts)
    if alerts:
        message += "\n\n" + "\n".join(alerts)
    send(message, client)
    return message
