import json
from datetime import date

from app.models import AdAccount, AdStat, GclidMap, Lead, PageView, Visitor


def post(client, payload):
    return client.post("/api/v1/collect", content=json.dumps(payload), headers={"content-type": "text/plain"})


def test_tracker_js_served(client, project):
    r = client.get(f"/t/{project.public_key}.js")
    assert r.status_code == 200
    assert project.public_key in r.text
    assert "https://analytics.example.com/api/v1/collect" in r.text
    assert "dvabileta.com.ua" in r.text
    assert client.get("/t/pk_unknown.js").status_code == 404


def test_pageview_and_last_touch_not_overwritten_by_direct(client, project, session):
    k = project.public_key
    r = post(client, {"k": k, "vid": "v1", "t": "pv", "url": "https://dvabileta.com.ua/?gclid=G1",
                      "touch": {"gclid": "G1", "landing": "https://dvabileta.com.ua/?gclid=G1"}})
    assert r.json()["ok"]
    # прямой заход позже не должен затереть рекламное касание
    post(client, {"k": k, "vid": "v1", "t": "pv", "url": "https://dvabileta.com.ua/", "touch": {}})
    session.expire_all()
    v = session.get(Visitor, (project.id, "v1"))
    assert v.pageviews == 2
    assert json.loads(v.last_touch)["gclid"] == "G1"
    assert session.query(PageView).count() == 2


def test_form_lead_attributed_to_campaign_by_gclid(client, project, session):
    acc = AdAccount(project_id=project.id, customer_id="5703538917", name="dvabileta")
    session.add(acc)
    session.commit()
    session.add(AdStat(project_id=project.id, ad_account_id=acc.id, date=date(2026, 12, 1), campaign_id="111",
                       campaign_name="[Search]_Брендовая", clicks=10, cost=100))
    session.add(GclidMap(gclid="G1", ad_account_id=acc.id, campaign_id="111", keyword="два билета",
                         date=date(2026, 12, 1)))
    session.commit()

    r = post(client, {"k": project.public_key, "vid": "v1", "t": "lead", "kind": "form",
                      "url": "https://dvabileta.com.ua/services",
                      "touch": {"gclid": "G1"}, "data": {"name": "Иван", "phone": "+380501112233"}})
    assert r.json()["ok"]
    lead = session.query(Lead).one()
    assert lead.channel == "google_ads"
    assert lead.campaign_id == "111"
    assert lead.campaign_name == "[Search]_Брендовая"
    assert lead.keyword == "два билета"
    assert lead.phone == "+380501112233"


def test_lead_uses_visitor_touch_and_utm_campaign_id(client, project, session):
    acc = AdAccount(project_id=project.id, customer_id="5703538917")
    session.add(acc)
    session.commit()
    session.add(AdStat(project_id=project.id, ad_account_id=acc.id, date=date(2026, 12, 1), campaign_id="222",
                       campaign_name="UA / Билеты на автобус", clicks=5, cost=50))
    session.commit()
    k = project.public_key
    post(client, {"k": k, "vid": "v2", "t": "pv",
                  "touch": {"source": "google", "medium": "cpc", "campaign": "222", "term": "автобус киев"}})
    # заявка без касания в payload — берём последнее касание посетителя
    post(client, {"k": k, "vid": "v2", "t": "lead", "kind": "call_click", "data": {"href": "tel:+380"}})
    lead = session.query(Lead).one()
    assert lead.kind == "call_click"
    assert lead.channel == "google_ads"
    assert lead.campaign_id == "222"
    assert lead.keyword == "автобус киев"


def test_organic_and_direct_channels(client, project, session):
    k = project.public_key
    post(client, {"k": k, "vid": "a", "t": "lead", "data": {"email": "a@b.c"},
                  "touch": {"referrer": "https://www.google.com/"}})
    post(client, {"k": k, "vid": "b", "t": "lead", "data": {"email": "b@b.c"}, "touch": {}})
    channels = sorted(l.channel for l in session.query(Lead))
    assert channels == ["direct", "organic"]


def test_collect_rejects_unknown_project_and_bots(client, project):
    assert post(client, {"k": "nope", "vid": "x", "t": "pv"}).status_code == 404
    r = client.post("/api/v1/collect", content=json.dumps({"k": project.public_key, "vid": "x", "t": "pv"}),
                    headers={"user-agent": "Googlebot/2.1"})
    assert r.json().get("skipped") == "bot"


def test_server_api_creates_and_updates_sale(client, project, session):
    post(client, {"k": project.public_key, "vid": "v9", "t": "pv",
                  "touch": {"source": "google", "medium": "cpc", "campaign": "Brand"}})
    h = {"X-Api-Key": project.secret_key}
    r = client.post("/api/v1/leads", json={"external_id": "B-1", "kind": "booking", "visitor_id": "v9",
                                           "phone": "+380"}, headers=h)
    assert r.status_code == 200 and r.json()["channel"] == "google_ads"
    r = client.post("/api/v1/leads", json={"external_id": "B-1", "value": 1500}, headers=h)
    assert r.status_code == 200
    lead = session.query(Lead).one()
    assert lead.status == "sale" and lead.value == 1500 and lead.channel == "google_ads"
    assert client.post("/api/v1/leads", json={}, headers={"X-Api-Key": "bad"}).status_code == 401
