from datetime import date, datetime, timedelta

import httpx

from app import telegram
from app.models import AdAccount, AdStat, Lead
from app.reports import build_report


def seed(session, project):
    acc = AdAccount(project_id=project.id, customer_id="5703538917", name="dvabileta")
    session.add(acc)
    session.commit()
    day = date(2026, 12, 1)
    session.add_all([
        AdStat(project_id=project.id, ad_account_id=acc.id, date=day, campaign_id="111", campaign_name="Brand",
               impressions=100, clicks=10, cost=300),
        AdStat(project_id=project.id, ad_account_id=acc.id, date=day, campaign_id="222", campaign_name="Generic",
               impressions=200, clicks=20, cost=700),
    ])
    noon = datetime(2026, 12, 1, 10, 0)
    session.add_all([
        Lead(project_id=project.id, created_at=noon, kind="form", channel="google_ads", campaign_id="111",
             campaign_name="Brand", status="sale", value=2000),
        Lead(project_id=project.id, created_at=noon, kind="form", channel="google_ads", campaign_id="222",
             campaign_name="Generic"),
        Lead(project_id=project.id, created_at=noon, kind="call_click", channel="google_ads", campaign_id="222"),
        Lead(project_id=project.id, created_at=noon, kind="form", channel="organic"),
    ])
    session.commit()
    return day


def test_report_numbers(session, project):
    day = seed(session, project)
    rep = build_report(session, project.id, day, day)
    t = rep.totals
    assert t.spend == 1000 and t.clicks == 30
    assert t.leads == 3 and t.google_leads == 2 and t.contacts == 1
    assert t.cpl == 500 and t.google_revenue == 2000 and t.roas == 2
    camps = {r.key: r for r in rep.campaigns}
    assert camps["111"].leads == 1 and camps["111"].cpl == 300 and camps["111"].revenue == 2000
    assert camps["222"].leads == 1 and camps["222"].contacts == 1
    assert {r.key for r in rep.channels} == {"google_ads", "organic"}
    assert rep.daily[0]["google_leads"] == 2


def test_login_required_and_pages_render(client, auth_client, session, project):
    seed(session, project)
    assert client.cookies  # авторизован
    for url in ["/", f"/p/{project.id}?start=2026-12-01&end=2026-12-01", f"/p/{project.id}/leads?period=365",
                f"/p/{project.id}/settings"]:
        r = auth_client.get(url)
        assert r.status_code == 200, url
    page = auth_client.get(f"/p/{project.id}?start=2026-12-01&end=2026-12-01").text
    assert "Brand" in page and "Цена заявки" in page
    assert "/t/" + project.public_key + ".js" in auth_client.get(f"/p/{project.id}/settings").text


def test_anonymous_redirected(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert client.post("/login", data={"password": "wrong"}, follow_redirects=False).headers["location"] == "/login"


def test_create_project_and_add_account_and_update_lead(auth_client, session):
    r = auth_client.post("/projects", data={"name": "Тест", "domain": "https://www.Test.com/", "currency": "uah"},
                         follow_redirects=False)
    assert r.status_code == 303
    from app.models import GoogleConnection, Project

    p = session.query(Project).one()
    assert p.domain == "test.com" and p.currency == "UAH"
    conn = GoogleConnection(email="a@b.c", refresh_token="rt")
    session.add(conn)
    session.commit()
    auth_client.post(f"/p/{p.id}/accounts", data={"connection_id": conn.id, "customer_id": "570-353-8917"})
    acc = session.query(AdAccount).one()
    assert acc.customer_id == "5703538917" and acc.login_customer_id == "5703538917"

    auth_client.post(f"/p/{p.id}/leads", data={"name": "Олег", "status": "sale", "value": "1 200", "channel": "direct"})
    lead = session.query(Lead).one()
    assert lead.value == 1200 and lead.status == "sale" and lead.kind == "manual"
    auth_client.post(f"/p/{p.id}/leads/{lead.id}", data={"status": "rejected", "value": ""})
    session.refresh(lead)
    assert lead.status == "rejected"


def test_telegram_daily_report_and_alert(session, project, monkeypatch):
    seed(session, project)
    project.alert_min_spend = 100
    session.add(AdStat(project_id=project.id, ad_account_id=1, date=date(2026, 12, 2), campaign_id="111",
                       campaign_name="Brand", clicks=5, cost=400))
    session.commit()
    monkeypatch.setattr(telegram.settings, "telegram_bot_token", "T")
    monkeypatch.setattr(telegram.settings, "telegram_chat_id", "42")
    sent = []

    def handler(request):
        sent.append(request)
        return httpx.Response(200, json={"ok": True})

    msg = telegram.daily_report(session, day=date(2026, 12, 2), client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert "Расход Google Ads: 400 UAH" in msg
    assert "заявок из Google Ads нет" in msg
    assert len(sent) == 1
