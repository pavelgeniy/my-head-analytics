from datetime import date

import httpx

from app import google_ads
from app.models import AdAccount, AdStat, GclidMap, Lead


def make_transport(calls):
    def handler(request: httpx.Request):
        calls.append(request)
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "AT", "expires_in": 3600})
        body = request.content.decode()
        assert request.headers["developer-token"] == "dev-token"
        assert request.headers["login-customer-id"] == "1112223333"
        if "FROM campaign" in body:
            return httpx.Response(200, json=[{"results": [
                {"campaign": {"id": "111", "name": "Brand"}, "segments": {"date": "2026-12-01"},
                 "metrics": {"impressions": "100", "clicks": "10", "costMicros": "250500000", "conversions": 2.0}},
                {"campaign": {"id": "222", "name": "Generic"}, "segments": {"date": "2026-12-01"},
                 "metrics": {"impressions": "50", "clicks": "5", "costMicros": "100000000"}},
                {"campaign": {"id": "333", "name": "Paused"}, "segments": {"date": "2026-12-01"},
                 "metrics": {}},
            ]}])
        if "FROM click_view" in body:
            return httpx.Response(200, json=[{"results": [
                {"clickView": {"gclid": "G1", "keywordInfo": {"text": "билеты"}}, "campaign": {"id": "222"},
                 "adGroup": {"id": "9"}, "segments": {"date": "2026-12-01"}}]}])
        return httpx.Response(400, json={"error": "unexpected"})

    return httpx.MockTransport(handler)


def test_sync_account_stores_stats_and_reattributes(session, project):
    google_ads._token_cache.clear()
    acc = AdAccount(project_id=project.id, customer_id="5703538917", login_customer_id="1112223333")
    session.add(acc)
    # заявка с gclid пришла раньше, чем Google отдал клик
    lead = Lead(project_id=project.id, channel="google_ads", gclid="G1", kind="form")
    session.add(lead)
    session.commit()

    calls = []
    http = httpx.Client(transport=make_transport(calls))
    client = google_ads.AdsClient("RT", "1112223333", client=http)
    res = google_ads.sync_account(session, acc, today=date(2026, 12, 2), client=client)

    assert res["stats"] == 3
    rows = {s.campaign_id: s for s in session.query(AdStat)}
    assert set(rows) == {"111", "222"}  # пустые строки не сохраняем
    assert rows["111"].cost == 250.5 and rows["111"].clicks == 10
    assert session.get(GclidMap, "G1").campaign_id == "222"
    session.refresh(lead)
    assert lead.campaign_id == "222" and lead.campaign_name == "Generic" and lead.keyword == "билеты"
    assert acc.backfilled and acc.last_error == ""

    # повторная загрузка перезаписывает период, а не дублирует
    google_ads.sync_account(session, acc, today=date(2026, 12, 2), client=client)
    assert session.query(AdStat).count() == 2


def test_sync_error_saved_on_account(session, project):
    google_ads._token_cache.clear()
    acc = AdAccount(project_id=project.id, customer_id="5703538917", login_customer_id="1112223333")
    session.add(acc)
    session.commit()

    def handler(request):
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "AT2", "expires_in": 3600})
        return httpx.Response(403, json={"error": {"message": "DEVELOPER_TOKEN_NOT_APPROVED"}})

    client = google_ads.AdsClient("RT2", "1112223333", client=httpx.Client(transport=httpx.MockTransport(handler)))
    try:
        google_ads.sync_account(session, acc, today=date(2026, 12, 2), client=client)
    except google_ads.GoogleAdsError:
        pass
    session.refresh(acc)
    assert "DEVELOPER_TOKEN_NOT_APPROVED" in acc.last_error


def test_auth_url_contains_adwords_scope():
    url = google_ads.auth_url("st")
    assert "auth%2Fadwords" in url and "access_type=offline" in url and "state=st" in url
