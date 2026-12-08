"""Фоновые задачи: загрузка Google Ads и ежедневный отчёт."""
import logging

from apscheduler.schedulers.background import BackgroundScheduler

from .config import settings
from .db import SessionLocal

log = logging.getLogger(__name__)


def job_sync():
    from .google_ads import sync_all

    with SessionLocal() as session:
        log.info("Google Ads sync: %s", sync_all(session))


def job_daily_report():
    from .telegram import daily_report

    with SessionLocal() as session:
        daily_report(session)


def start_scheduler() -> BackgroundScheduler:
    sched = BackgroundScheduler(timezone=settings.timezone)
    sched.add_job(job_sync, "interval", hours=settings.sync_interval_hours, id="sync", max_instances=1,
                  coalesce=True)
    sched.add_job(job_sync, "cron", hour=6, minute=15, id="sync_morning", max_instances=1, coalesce=True)
    sched.add_job(job_daily_report, "cron", hour=settings.daily_report_hour, minute=0, id="daily_report")
    sched.start()
    return sched
