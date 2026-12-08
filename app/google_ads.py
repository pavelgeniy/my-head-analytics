"""Google Ads: вход через Google (OAuth) и загрузка статистики по REST API.

Доступ только на чтение: мы ничего не меняем в рекламных кабинетах.
"""
from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta
from urllib.parse import urlencode

import httpx
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .attribution import reattribute_pending
from .config import settings
from .models import AdAccount, AdStat, GclidMap, GoogleConnection, utcnow

log = logging.getLogger(__name__)

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
SCOPES = "https://www.googleapis.com/auth/adwords openid email"


class GoogleAdsError(Exception):
    pass


def redirect_uri() -> str:
    return settings.base_url + "/google/callback"


def auth_url(state: str) -> str:
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": redirect_uri(),
        "response_type": "code",
        "scope": SCOPES,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
    }
    return AUTH_URL + "?" + urlencode(params)


def exchange_code(code: str, client: httpx.Client | None = None) -> tuple[str, str]:
    """Код из OAuth → (refresh_token, email)."""
    client = client or httpx.Client(timeout=30)
    resp = client.post(
        TOKEN_URL,
        data={
            "code": code,
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "redirect_uri": redirect_uri(),
            "grant_type": "authorization_code",
        },
    )
    if resp.status_code != 200:
        raise GoogleAdsError(f"Google не выдал токен: {resp.text[:300]}")
    data = resp.json()
    refresh = data.get("refresh_token")
    if not refresh:
        raise GoogleAdsError("Google не вернул refresh_token. Отзовите доступ в аккаунте Google и подключите заново.")
    email = ""
    try:
        info = client.get(USERINFO_URL, headers={"Authorization": f"Bearer {data['access_token']}"})
        email = info.json().get("email", "")
    except Exception:  # noqa: BLE001 — email не обязателен
        pass
    return refresh, email


_token_cache: dict[str, tuple[str, float]] = {}


def access_token(refresh_token: str, client: httpx.Client) -> str:
    cached = _token_cache.get(refresh_token)
    if cached and cached[1] > time.time() + 60:
        return cached[0]
    resp = client.post(
        TOKEN_URL,
        data={
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        },
    )
    if resp.status_code != 200:
        raise GoogleAdsError(f"Не удалось обновить доступ Google: {resp.text[:300]}")
    data = resp.json()
    _token_cache[refresh_token] = (data["access_token"], time.time() + int(data.get("expires_in", 3600)))
    return data["access_token"]


class AdsClient:
    def __init__(self, refresh_token: str, login_customer_id: str | None = None, client: httpx.Client | None = None):
        self.client = client or httpx.Client(timeout=120)
        self.refresh_token = refresh_token
        if login_customer_id is None:
            login_customer_id = settings.google_ads_login_customer_id
        self.login_customer_id = login_customer_id.replace("-", "")
        self.base = f"https://googleads.googleapis.com/{settings.google_ads_api_version}"

    def _headers(self) -> dict:
        if not settings.google_ads_developer_token:
            raise GoogleAdsError("Не задан GOOGLE_ADS_DEVELOPER_TOKEN")
        h = {
            "Authorization": f"Bearer {access_token(self.refresh_token, self.client)}",
            "developer-token": settings.google_ads_developer_token,
        }
        if self.login_customer_id:
            h["login-customer-id"] = self.login_customer_id
        return h

    def _check(self, resp: httpx.Response):
        if resp.status_code != 200:
            raise GoogleAdsError(f"Google Ads API {resp.status_code}: {resp.text[:500]}")
        return resp.json()

    def list_accessible_customers(self) -> list[str]:
        data = self._check(self.client.get(f"{self.base}/customers:listAccessibleCustomers", headers=self._headers()))
        return [r.split("/")[-1] for r in data.get("resourceNames", [])]

    def search(self, customer_id: str, query: str) -> list[dict]:
        resp = self.client.post(
            f"{self.base}/customers/{customer_id}/googleAds:searchStream",
            headers=self._headers(),
            json={"query": query},
        )
        batches = self._check(resp)
        if isinstance(batches, dict):
            batches = [batches]
        rows: list[dict] = []
        for batch in batches:
            rows.extend(batch.get("results", []))
        return rows

    def customer_info(self, customer_id: str) -> dict:
        rows = self.search(
            customer_id,
            "SELECT customer.id, customer.descriptive_name, customer.currency_code, customer.manager "
            "FROM customer LIMIT 1",
        )
        c = rows[0].get("customer", {}) if rows else {}
        return {
            "id": str(c.get("id", customer_id)),
            "name": c.get("descriptiveName", ""),
            "currency": c.get("currencyCode", ""),
            "manager": bool(c.get("manager", False)),
        }

    def client_accounts(self, manager_id: str) -> list[dict]:
        """Кабинеты под управляющим аккаунтом (MCC)."""
        rows = self.search(
            manager_id,
            "SELECT customer_client.id, customer_client.descriptive_name, customer_client.currency_code, "
            "customer_client.manager, customer_client.status FROM customer_client "
            "WHERE customer_client.level <= 1",
        )
        out = []
        for r in rows:
            c = r.get("customerClient", {})
            if c.get("manager") or c.get("status", "ENABLED") != "ENABLED":
                continue
            out.append(
                {
                    "id": str(c.get("id")),
                    "name": c.get("descriptiveName", ""),
                    "currency": c.get("currencyCode", ""),
                    "manager_id": manager_id,
                }
            )
        return out


def campaign_query(start: date, end: date) -> str:
    return (
        "SELECT campaign.id, campaign.name, segments.date, metrics.impressions, metrics.clicks, "
        "metrics.cost_micros, metrics.conversions FROM campaign "
        f"WHERE segments.date BETWEEN '{start.isoformat()}' AND '{end.isoformat()}'"
    )


def click_view_query(day: date) -> str:
    return (
        "SELECT click_view.gclid, campaign.id, ad_group.id, click_view.keyword_info.text, segments.date "
        f"FROM click_view WHERE segments.date = '{day.isoformat()}'"
    )


def parse_campaign_rows(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        camp, seg, m = r.get("campaign", {}), r.get("segments", {}), r.get("metrics", {})
        out.append(
            {
                "campaign_id": str(camp.get("id", "")),
                "campaign_name": camp.get("name", ""),
                "date": date.fromisoformat(seg["date"]),
                "impressions": int(m.get("impressions", 0) or 0),
                "clicks": int(m.get("clicks", 0) or 0),
                "cost": int(m.get("costMicros", 0) or 0) / 1_000_000,
                "conversions": float(m.get("conversions", 0) or 0),
            }
        )
    return out


def store_stats(session: Session, account: AdAccount, start: date, end: date, rows: list[dict]) -> int:
    """Перезаписываем период целиком: Google уточняет расходы задним числом."""
    session.execute(
        delete(AdStat).where(AdStat.ad_account_id == account.id, AdStat.date >= start, AdStat.date <= end)
    )
    merged: dict[tuple, dict] = {}
    for row in rows:
        key = (row["date"], row["campaign_id"])
        if key in merged:  # на всякий случай суммируем дубли
            for f in ("impressions", "clicks", "cost", "conversions"):
                merged[key][f] += row[f]
        else:
            merged[key] = dict(row)
    for row in merged.values():
        if not (row["impressions"] or row["clicks"] or row["cost"] or row["conversions"]):
            continue
        session.add(AdStat(project_id=account.project_id, ad_account_id=account.id, **row))
    return len(merged)


def store_clicks(session: Session, account: AdAccount, rows: list[dict]) -> int:
    n = 0
    for r in rows:
        cv = r.get("clickView", {})
        gclid = cv.get("gclid")
        if not gclid:
            continue
        obj = session.get(GclidMap, gclid) or GclidMap(gclid=gclid)
        obj.ad_account_id = account.id
        obj.campaign_id = str(r.get("campaign", {}).get("id", ""))
        obj.ad_group_id = str(r.get("adGroup", {}).get("id", ""))
        obj.keyword = (cv.get("keywordInfo", {}) or {}).get("text", "")[:300]
        obj.date = date.fromisoformat(r.get("segments", {}).get("date"))
        session.merge(obj)
        n += 1
    return n


def sync_account(session: Session, account: AdAccount, today: date | None = None, client: AdsClient | None = None) -> dict:
    """Загрузить статистику одного кабинета."""
    today = today or datetime.now().date()
    if client is None:
        if not account.connection:
            raise GoogleAdsError("Кабинет не привязан к Google-аккаунту")
        client = AdsClient(account.connection.refresh_token, account.login_customer_id or None)
    days = settings.backfill_days if not account.backfilled else settings.refresh_days
    start = today - timedelta(days=days)
    cid = account.customer_id.replace("-", "")
    try:
        rows = parse_campaign_rows(client.search(cid, campaign_query(start, today)))
        n_stats = store_stats(session, account, start, today, rows)
        n_clicks = 0
        for back in range(0, 3):  # click_view: только по одному дню за запрос
            day = today - timedelta(days=back)
            try:
                n_clicks += store_clicks(session, account, client.search(cid, click_view_query(day)))
            except GoogleAdsError as exc:  # click_view недоступен для некоторых типов кампаний — не критично
                log.warning("click_view %s %s: %s", cid, day, exc)
        account.backfilled = True
        account.last_synced_at = utcnow()
        account.last_error = ""
        session.commit()
        fixed = reattribute_pending(session, account.project_id)
        return {"stats": n_stats, "clicks": n_clicks, "reattributed": fixed}
    except GoogleAdsError as exc:
        session.rollback()
        account.last_error = str(exc)[:1000]
        session.commit()
        raise


def sync_all(session: Session) -> dict:
    result = {"ok": 0, "failed": 0}
    for account in session.scalars(select(AdAccount).where(AdAccount.enabled.is_(True), AdAccount.platform == "google_ads")):
        try:
            sync_account(session, account)
            result["ok"] += 1
        except Exception as exc:  # noqa: BLE001 — один кабинет не должен ломать остальные
            log.exception("sync failed for %s: %s", account.customer_id, exc)
            result["failed"] += 1
    return result


def discover_accounts(connection: GoogleConnection) -> list[dict]:
    """Все кабинеты, доступные Google-аккаунту (включая клиентов MCC)."""
    client = AdsClient(connection.refresh_token, login_customer_id="")
    found: dict[str, dict] = {}
    for cid in client.list_accessible_customers():
        try:
            info = AdsClient(connection.refresh_token, login_customer_id=cid, client=client.client).customer_info(cid)
        except GoogleAdsError as exc:
            log.warning("customer %s: %s", cid, exc)
            continue
        if info["manager"]:
            mc = AdsClient(connection.refresh_token, login_customer_id=cid, client=client.client)
            for child in mc.client_accounts(cid):
                found.setdefault(child["id"], child)
        else:
            info["manager_id"] = ""
            found[info["id"]] = info
    return sorted(found.values(), key=lambda x: x["name"].lower())
