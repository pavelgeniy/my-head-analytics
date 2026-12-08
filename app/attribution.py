"""Определяем, откуда пришла заявка: канал и кампания Google Ads."""
from __future__ import annotations

import json
from urllib.parse import urlparse

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import AdAccount, AdStat, GclidMap, Lead

PAID_MEDIUMS = {"cpc", "ppc", "paid", "paidsearch", "paid_search", "cpm", "display", "paid_social"}
SEARCH_ENGINES = ("google.", "bing.", "yahoo.", "duckduckgo.", "yandex.", "ecosia.", "baidu.")
SOCIAL = ("facebook.", "instagram.", "t.me", "telegram.", "tiktok.", "youtube.", "linkedin.", "twitter.", "x.com", "viber.")

TOUCH_FIELDS = ("source", "medium", "campaign", "term", "content", "gclid", "referrer", "landing")

CHANNEL_NAMES = {
    "google_ads": "Google Ads",
    "paid_other": "Другая платная реклама",
    "utm": "Другие метки UTM",
    "organic": "Поиск (SEO)",
    "social": "Соцсети и мессенджеры",
    "referral": "Переходы с сайтов",
    "direct": "Прямые / неизвестно",
}


def _host(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""


def normalize_touch(raw: dict | None) -> dict:
    """Оставляем только известные поля касания, обрезаем длину."""
    raw = raw or {}
    touch = {}
    for key in TOUCH_FIELDS:
        val = raw.get(key)
        if val is None and key in ("source", "medium", "campaign", "term", "content"):
            val = raw.get("utm_" + key)
        if val:
            touch[key] = str(val)[:500]
    for alt in ("gbraid", "wbraid"):
        if not touch.get("gclid") and raw.get(alt):
            touch["gclid"] = str(raw[alt])[:200]
    return touch


def classify(touch: dict, own_domain: str = "") -> str:
    """Канал по касанию."""
    source = (touch.get("source") or "").lower()
    medium = (touch.get("medium") or "").lower()
    if touch.get("gclid"):
        return "google_ads"
    if source in {"google", "google_ads", "googleads", "adwords"} and medium in PAID_MEDIUMS:
        return "google_ads"
    if source or medium:
        return "paid_other" if medium in PAID_MEDIUMS else "utm"
    host = _host(touch.get("referrer", ""))
    if not host:
        return "direct"
    own = own_domain.lower().removeprefix("www.")
    if own and (host == own or host.endswith("." + own)):
        return "direct"
    if any(s in host for s in SEARCH_ENGINES):
        return "organic"
    if any(s in host for s in SOCIAL):
        return "social"
    return "referral"


def is_meaningful(touch: dict, own_domain: str = "") -> bool:
    return classify(touch, own_domain) != "direct"


def merge_last_touch(old_json: str, new_touch: dict, own_domain: str = "") -> str:
    """Последнее НЕпрямое касание: прямой заход не затирает рекламный клик."""
    if new_touch and is_meaningful(new_touch, own_domain):
        return json.dumps(new_touch, ensure_ascii=False)
    return old_json or "{}"


def resolve_campaign(session: Session, project_id: int, gclid: str, utm_campaign: str):
    """Возвращает (ad_account_id, campaign_id, campaign_name, keyword) или None.

    1) по gclid из отчёта click_view;
    2) utm_campaign = ID кампании (шаблон отслеживания {campaignid});
    3) utm_campaign = название кампании.
    """
    account_ids = select(AdAccount.id).where(AdAccount.project_id == project_id)
    if gclid:
        row = session.get(GclidMap, gclid)
        if row and row.ad_account_id in set(session.scalars(account_ids)):
            name = session.scalar(
                select(AdStat.campaign_name)
                .where(AdStat.ad_account_id == row.ad_account_id, AdStat.campaign_id == row.campaign_id)
                .order_by(AdStat.date.desc())
                .limit(1)
            )
            return row.ad_account_id, row.campaign_id, name or "", row.keyword
    utm = (utm_campaign or "").strip()
    if not utm:
        return None
    if utm.isdigit():
        cond = AdStat.campaign_id == utm
    else:
        cond = func.lower(AdStat.campaign_name) == utm.lower()
    row = session.execute(
        select(AdStat.ad_account_id, AdStat.campaign_id, AdStat.campaign_name)
        .where(AdStat.project_id == project_id, cond)
        .order_by(AdStat.date.desc())
        .limit(1)
    ).first()
    if row:
        return row[0], row[1], row[2], ""
    return None


def apply_touch(session: Session, lead: Lead, touch: dict, own_domain: str = "") -> None:
    """Записывает в заявку источник и находит кампанию."""
    lead.source = touch.get("source", "")
    lead.medium = touch.get("medium", "")
    lead.utm_campaign = touch.get("campaign", "")
    lead.utm_term = touch.get("term", "")
    lead.utm_content = touch.get("content", "")
    lead.gclid = touch.get("gclid", "")
    lead.referrer = touch.get("referrer", "")
    lead.landing_url = touch.get("landing", "")
    lead.channel = classify(touch, own_domain)
    attribute_campaign(session, lead)


def attribute_campaign(session: Session, lead: Lead) -> bool:
    if lead.channel != "google_ads":
        return False
    found = resolve_campaign(session, lead.project_id, lead.gclid, lead.utm_campaign)
    if not found:
        return False
    lead.ad_account_id, lead.campaign_id, lead.campaign_name, keyword = found
    if keyword and not lead.keyword:
        lead.keyword = keyword
    elif not lead.keyword and lead.utm_term:
        lead.keyword = lead.utm_term
    return True


def reattribute_pending(session: Session, project_id: int | None = None) -> int:
    """Заявки из Google Ads без кампании: пробуем ещё раз после свежей загрузки click_view."""
    q = select(Lead).where(Lead.channel == "google_ads", Lead.campaign_id == "")
    if project_id is not None:
        q = q.where(Lead.project_id == project_id)
    fixed = 0
    for lead in session.scalars(q):
        if attribute_campaign(session, lead):
            fixed += 1
    session.commit()
    return fixed
