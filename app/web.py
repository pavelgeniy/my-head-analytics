"""Веб-интерфейс: вход, проекты, дашборд, заявки, настройки."""
from __future__ import annotations

import hmac
import json
import secrets
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import google_ads
from .attribution import CHANNEL_NAMES
from .config import settings
from .db import get_session
from .models import LEAD_KINDS, LEAD_STATUSES, AdAccount, GoogleConnection, Lead, Project, utcnow
from .reports import build_report, change_pct, local_date, totals, tz, utc_bounds
from .tracking import gtm_snippet

router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def money(v, cur=""):
    if v is None:
        return "—"
    s = f"{v:,.2f}" if abs(v) < 100 else f"{v:,.0f}"
    return s.replace(",", " ") + (f" {cur}" if cur else "")


def num(v):
    if v is None:
        return "—"
    return f"{v:,.0f}".replace(",", " ")


def pct(v, digits=1):
    return "—" if v is None else f"{v:.{digits}f}%"


def fmt_dt(dt):
    if not dt:
        return ""
    return dt.replace(tzinfo=__import__("zoneinfo").ZoneInfo("UTC")).astimezone(tz()).strftime("%d.%m.%Y %H:%M")


templates.env.filters.update(money=money, num=num, pct=pct, dt=fmt_dt)
templates.env.globals.update(
    CHANNEL_NAMES=CHANNEL_NAMES, LEAD_KINDS=LEAD_KINDS, LEAD_STATUSES=LEAD_STATUSES, change_pct=change_pct
)


class LoginRequired(Exception):
    pass


def require_login(request: Request):
    if not request.session.get("auth"):
        raise LoginRequired()


def redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def get_project(session: Session, project_id: int) -> Project:
    project = session.get(Project, project_id)
    if not project:
        raise HTTPException(404, "Проект не найден")
    return project


def flash(request: Request, text: str, kind: str = "ok"):
    request.session["flash"] = {"text": text, "kind": kind}


def render(request: Request, name: str, **ctx):
    ctx["flash"] = request.session.pop("flash", None)
    ctx["request"] = request
    return templates.TemplateResponse(request, name, ctx)


# ---------------- вход ----------------


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return render(request, "login.html", configured=bool(settings.admin_password))


@router.post("/login")
def login(request: Request, password: str = Form(...)):
    if settings.admin_password and hmac.compare_digest(password, settings.admin_password):
        request.session["auth"] = True
        return redirect("/")
    flash(request, "Неверный пароль", "error")
    return redirect("/login")


@router.get("/logout")
def logout(request: Request):
    request.session.clear()
    return redirect("/login")


# ---------------- проекты ----------------


def period_from_request(request: Request) -> tuple[date, date, str]:
    today = datetime.now(tz()).date()
    p = request.query_params.get("period", "30")
    try:
        if request.query_params.get("start") and request.query_params.get("end"):
            s = date.fromisoformat(request.query_params["start"])
            e = date.fromisoformat(request.query_params["end"])
            if s <= e:
                return s, e, "custom"
    except ValueError:
        pass
    if p == "today":
        return today, today, p
    if p == "yesterday":
        y = today - timedelta(days=1)
        return y, y, p
    if p == "month":
        return today.replace(day=1), today, p
    if p == "prev_month":
        last = today.replace(day=1) - timedelta(days=1)
        return last.replace(day=1), last, p
    days = int(p) if p.isdigit() and int(p) in (7, 14, 30, 90, 180, 365) else 30
    return today - timedelta(days=days - 1), today, str(days)


@router.get("/", response_class=HTMLResponse, dependencies=[Depends(require_login)])
def projects(request: Request, session: Session = Depends(get_session)):
    start, end, period = period_from_request(request)
    items = [(p, totals(session, p.id, start, end)) for p in session.scalars(select(Project).order_by(Project.name))]
    return render(request, "projects.html", items=items, start=start, end=end, period=period)


@router.post("/projects", dependencies=[Depends(require_login)])
def create_project(
    request: Request,
    name: str = Form(...),
    domain: str = Form(""),
    currency: str = Form("UAH"),
    session: Session = Depends(get_session),
):
    domain = domain.strip().lower().removeprefix("https://").removeprefix("http://").removeprefix("www.").strip("/")
    p = Project(name=name.strip()[:200], domain=domain, currency=(currency.strip().upper() or "UAH")[:8])
    session.add(p)
    session.commit()
    flash(request, "Проект создан. Установите код отслеживания и подключите Google Ads.")
    return redirect(f"/p/{p.id}/settings")


@router.get("/p/{project_id}", response_class=HTMLResponse, dependencies=[Depends(require_login)])
def dashboard(project_id: int, request: Request, session: Session = Depends(get_session)):
    project = get_project(session, project_id)
    start, end, period = period_from_request(request)
    rep = build_report(session, project.id, start, end)
    return render(
        request,
        "dashboard.html",
        project=project,
        rep=rep,
        start=start,
        end=end,
        period=period,
        daily_json=json.dumps(rep.daily),
        accounts=project.ad_accounts,
    )


# ---------------- заявки ----------------


@router.get("/p/{project_id}/leads", response_class=HTMLResponse, dependencies=[Depends(require_login)])
def leads_page(project_id: int, request: Request, session: Session = Depends(get_session)):
    project = get_project(session, project_id)
    start, end, period = period_from_request(request)
    a, b = utc_bounds(start, end)
    q = select(Lead).where(Lead.project_id == project.id, Lead.created_at >= a, Lead.created_at < b)
    channel = request.query_params.get("channel", "")
    kind = request.query_params.get("kind", "")
    status = request.query_params.get("status", "")
    if channel:
        q = q.where(Lead.channel == channel)
    if kind:
        q = q.where(Lead.kind == kind)
    if status:
        q = q.where(Lead.status == status)
    leads = list(session.scalars(q.order_by(Lead.created_at.desc()).limit(500)))
    return render(request, "leads.html", project=project, leads=leads, start=start, end=end, period=period,
                  channel=channel, kind=kind, status=status)


@router.post("/p/{project_id}/leads/{lead_id}", dependencies=[Depends(require_login)])
def update_lead(
    project_id: int,
    lead_id: int,
    request: Request,
    status: str = Form(...),
    value: str = Form(""),
    session: Session = Depends(get_session),
):
    lead = session.get(Lead, lead_id)
    if not lead or lead.project_id != project_id or status not in LEAD_STATUSES:
        raise HTTPException(404)
    lead.status = status
    try:
        lead.value = max(0.0, float(value.replace(",", ".").replace(" ", ""))) if value.strip() else lead.value
    except ValueError:
        flash(request, "Сумма должна быть числом", "error")
    if status == "sale" and not lead.sale_at:
        lead.sale_at = utcnow()
    session.commit()
    back = request.headers.get("referer") or f"/p/{project_id}/leads"
    return redirect(back)


@router.post("/p/{project_id}/leads", dependencies=[Depends(require_login)])
def add_lead(
    project_id: int,
    request: Request,
    name: str = Form(""),
    phone: str = Form(""),
    channel: str = Form("direct"),
    campaign_id: str = Form(""),
    status: str = Form("new"),
    value: str = Form(""),
    note: str = Form(""),
    session: Session = Depends(get_session),
):
    """Ручное добавление (например, продажа по телефону)."""
    project = get_project(session, project_id)
    lead = Lead(project_id=project.id, kind="manual", name=name[:200], phone=phone[:64], note=note[:500],
                status=status if status in LEAD_STATUSES else "new",
                channel=channel if channel in CHANNEL_NAMES else "direct")
    try:
        lead.value = float(value.replace(",", ".").replace(" ", "")) if value.strip() else 0
    except ValueError:
        lead.value = 0
    if lead.status == "sale":
        lead.sale_at = utcnow()
    if campaign_id:
        lead.channel = "google_ads"
        lead.utm_campaign = campaign_id
        from .attribution import attribute_campaign

        attribute_campaign(session, lead)
    session.add(lead)
    session.commit()
    flash(request, "Заявка добавлена")
    return redirect(f"/p/{project_id}/leads")


# ---------------- настройки ----------------


@router.get("/p/{project_id}/settings", response_class=HTMLResponse, dependencies=[Depends(require_login)])
def settings_page(project_id: int, request: Request, session: Session = Depends(get_session)):
    project = get_project(session, project_id)
    connections = list(session.scalars(select(GoogleConnection)))
    discovered = request.session.pop("discovered", None)
    return render(
        request,
        "settings.html",
        project=project,
        snippet=gtm_snippet(project),
        connections=connections,
        discovered=discovered,
        base_url=settings.base_url,
        google_ready=bool(settings.google_client_id and settings.google_client_secret),
        dev_token=bool(settings.google_ads_developer_token),
    )


@router.post("/p/{project_id}/settings", dependencies=[Depends(require_login)])
def save_settings(
    project_id: int,
    request: Request,
    name: str = Form(...),
    domain: str = Form(""),
    currency: str = Form("UAH"),
    alert_min_spend: str = Form("0"),
    session: Session = Depends(get_session),
):
    project = get_project(session, project_id)
    project.name = name.strip()[:200]
    project.domain = domain.strip().lower().removeprefix("https://").removeprefix("http://").removeprefix("www.").strip("/")
    project.currency = (currency.strip().upper() or "UAH")[:8]
    try:
        project.alert_min_spend = max(0.0, float(alert_min_spend.replace(",", ".") or 0))
    except ValueError:
        pass
    session.commit()
    flash(request, "Сохранено")
    return redirect(f"/p/{project_id}/settings")


@router.post("/p/{project_id}/rotate-key", dependencies=[Depends(require_login)])
def rotate_key(project_id: int, request: Request, session: Session = Depends(get_session)):
    project = get_project(session, project_id)
    project.secret_key = "sk_" + secrets.token_hex(24)
    session.commit()
    flash(request, "Секретный ключ API заменён")
    return redirect(f"/p/{project_id}/settings")


@router.post("/p/{project_id}/discover", dependencies=[Depends(require_login)])
def discover(project_id: int, request: Request, connection_id: int = Form(...), session: Session = Depends(get_session)):
    conn = session.get(GoogleConnection, connection_id)
    if not conn:
        raise HTTPException(404)
    try:
        found = google_ads.discover_accounts(conn)
        request.session["discovered"] = {"connection_id": conn.id, "accounts": found}
        if not found:
            flash(request, "Google-аккаунт не видит ни одного рекламного кабинета", "error")
    except google_ads.GoogleAdsError as exc:
        flash(request, f"Ошибка Google Ads: {exc}", "error")
    return redirect(f"/p/{project_id}/settings#ads")


@router.post("/p/{project_id}/accounts", dependencies=[Depends(require_login)])
def add_account(
    project_id: int,
    request: Request,
    connection_id: int = Form(...),
    customer_id: str = Form(...),
    name: str = Form(""),
    currency: str = Form(""),
    manager_id: str = Form(""),
    session: Session = Depends(get_session),
):
    project = get_project(session, project_id)
    cid = "".join(ch for ch in customer_id if ch.isdigit())
    if len(cid) != 10:
        flash(request, "ID кабинета должен состоять из 10 цифр, например 570-353-8917", "error")
        return redirect(f"/p/{project_id}/settings#ads")
    exists = session.scalar(select(AdAccount).where(AdAccount.project_id == project.id, AdAccount.customer_id == cid))
    if exists:
        flash(request, "Этот кабинет уже подключён", "error")
        return redirect(f"/p/{project_id}/settings#ads")
    acc = AdAccount(project_id=project.id, customer_id=cid, name=name[:200], currency=currency[:8],
                    connection_id=connection_id, login_customer_id="".join(c for c in manager_id if c.isdigit()) or cid)
    session.add(acc)
    session.commit()
    flash(request, "Кабинет добавлен. Нажмите «Загрузить сейчас», первая загрузка берёт историю за 2 года.")
    return redirect(f"/p/{project_id}/settings#ads")


@router.post("/p/{project_id}/accounts/{account_id}/{action}", dependencies=[Depends(require_login)])
def account_action(project_id: int, account_id: int, action: str, request: Request,
                   session: Session = Depends(get_session)):
    acc = session.get(AdAccount, account_id)
    if not acc or acc.project_id != project_id:
        raise HTTPException(404)
    if action == "toggle":
        acc.enabled = not acc.enabled
        session.commit()
    elif action == "delete":
        session.delete(acc)
        session.commit()
        flash(request, "Кабинет отключён, его статистика удалена")
    elif action == "sync":
        try:
            res = google_ads.sync_account(session, acc)
            flash(request, f"Загружено: {res['stats']} строк статистики, {res['clicks']} кликов, "
                           f"заявок привязано к кампаниям: {res['reattributed']}")
        except Exception as exc:  # noqa: BLE001
            flash(request, f"Ошибка загрузки: {exc}", "error")
    else:
        raise HTTPException(404)
    return redirect(f"/p/{project_id}/settings#ads")


# ---------------- Google OAuth ----------------


@router.get("/google/connect", dependencies=[Depends(require_login)])
def google_connect(request: Request, project_id: int = 0):
    if not (settings.google_client_id and settings.google_client_secret):
        flash(request, "Сначала задайте GOOGLE_CLIENT_ID и GOOGLE_CLIENT_SECRET в .env", "error")
        return redirect(f"/p/{project_id}/settings#ads" if project_id else "/")
    state = secrets.token_urlsafe(24)
    request.session["oauth_state"] = state
    request.session["oauth_project"] = project_id
    return RedirectResponse(google_ads.auth_url(state), status_code=302)


@router.get("/google/callback", dependencies=[Depends(require_login)])
def google_callback(request: Request, code: str = "", state: str = "", error: str = "",
                    session: Session = Depends(get_session)):
    project_id = request.session.pop("oauth_project", 0)
    back = f"/p/{project_id}/settings#ads" if project_id else "/"
    expected = request.session.pop("oauth_state", None)
    if error or not code or not expected or not hmac.compare_digest(state, expected):
        flash(request, f"Подключение Google отменено {error}".strip(), "error")
        return redirect(back)
    try:
        refresh, email = google_ads.exchange_code(code)
    except google_ads.GoogleAdsError as exc:
        flash(request, str(exc), "error")
        return redirect(back)
    conn = session.scalar(select(GoogleConnection).where(GoogleConnection.email == email)) if email else None
    if conn:
        conn.refresh_token = refresh
    else:
        conn = GoogleConnection(email=email, refresh_token=refresh)
        session.add(conn)
    session.commit()
    flash(request, f"Google-аккаунт {email} подключён. Теперь выберите рекламные кабинеты.")
    return redirect(back)
