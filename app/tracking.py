"""Приём данных с сайта (код отслеживания) и от внешних систем (API)."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from .attribution import apply_touch, classify, merge_last_touch, normalize_touch
from .config import settings
from .db import get_session
from .models import LEAD_KINDS, LEAD_STATUSES, Lead, PageView, Project, Visitor, utcnow

router = APIRouter()

TRACKER_JS = (Path(__file__).parent / "static" / "tracker.js").read_text(encoding="utf-8")
BOT_MARKERS = ("bot", "spider", "crawl", "headless", "lighthouse", "preview")
MAX_BODY = 20_000


def render_tracker(project: Project) -> str:
    domain = (project.domain or "").lower().removeprefix("www.")
    return (
        TRACKER_JS.replace("__KEY__", project.public_key)
        .replace("__ENDPOINT__", settings.base_url + "/api/v1/collect")
        .replace("__DOMAIN__", domain)
    )


def gtm_snippet(project: Project) -> str:
    """Тег «Пользовательский HTML» для Google Tag Manager."""
    return (
        "<script>\n"
        "  window.mha = window.mha || function(){ (window.mha.q = window.mha.q || []).push(arguments); };\n"
        "  (function(){ var s = document.createElement('script'); s.async = true;\n"
        f"    s.src = '{settings.base_url}/t/{project.public_key}.js';\n"
        "    document.head.appendChild(s); })();\n"
        "</script>"
    )


@router.get("/t/{public_key}.js")
def tracker_js(public_key: str, session: Session = Depends(get_session)):
    project = session.scalar(select(Project).where(Project.public_key == public_key))
    if not project:
        return Response("/* unknown project */", media_type="application/javascript", status_code=404)
    return Response(
        render_tracker(project),
        media_type="application/javascript",
        headers={"Cache-Control": "public, max-age=600"},
    )


def _clip(val, n=200) -> str:
    return str(val or "").strip()[:n]


def _parse_value(val) -> float:
    try:
        return max(0.0, float(str(val).replace(",", ".").replace(" ", "")))
    except (TypeError, ValueError):
        return 0.0


def _upsert_visitor(session: Session, project: Project, vid: str, touch: dict, first: dict) -> Visitor:
    visitor = session.get(Visitor, (project.id, vid))
    if visitor is None:
        visitor = Visitor(project_id=project.id, id=vid, first_seen=utcnow(), pageviews=0)
        visitor.first_touch = json.dumps(first or touch or {}, ensure_ascii=False)
        visitor.last_touch = "{}"
        session.add(visitor)
    visitor.last_seen = utcnow()
    visitor.last_touch = merge_last_touch(visitor.last_touch, touch, project.domain)
    return visitor


@router.post("/api/v1/collect")
async def collect(request: Request, session: Session = Depends(get_session)):
    """Сюда шлёт данные код отслеживания (просмотры страниц и заявки)."""
    raw = await request.body()
    if len(raw) > MAX_BODY:
        return JSONResponse({"ok": False}, status_code=413)
    try:
        payload = json.loads(raw.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        return JSONResponse({"ok": False, "error": "bad json"}, status_code=400)
    ua = (request.headers.get("user-agent") or "").lower()
    if any(m in ua for m in BOT_MARKERS):
        return {"ok": True, "skipped": "bot"}

    project = session.scalar(select(Project).where(Project.public_key == str(payload.get("k", ""))))
    if not project:
        return JSONResponse({"ok": False, "error": "unknown project"}, status_code=404)
    vid = _clip(payload.get("vid"), 64)
    if not vid:
        return JSONResponse({"ok": False, "error": "no visitor"}, status_code=400)

    touch = normalize_touch(payload.get("touch") if isinstance(payload.get("touch"), dict) else {})
    first = normalize_touch(payload.get("first") if isinstance(payload.get("first"), dict) else {})
    visitor = _upsert_visitor(session, project, vid, touch, first)
    kind = payload.get("t")

    if kind == "pv":
        visitor.pageviews = (visitor.pageviews or 0) + 1
        session.add(
            PageView(
                project_id=project.id,
                visitor_id=vid,
                url=_clip(payload.get("url"), 1000),
                referrer=_clip(payload.get("ref"), 1000),
                channel=classify(touch, project.domain),
                gclid=touch.get("gclid", ""),
            )
        )
        session.commit()
        return {"ok": True}

    if kind == "lead":
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        lead_kind = _clip(payload.get("kind"), 32)
        if lead_kind not in LEAD_KINDS:
            lead_kind = "form"
        external_id = _clip(data.get("external_id"), 200) or None
        lead = None
        if external_id:
            lead = session.scalar(
                select(Lead).where(Lead.project_id == project.id, Lead.external_id == external_id)
            )
        if lead is None:
            lead = Lead(project_id=project.id, external_id=external_id, kind=lead_kind)
            session.add(lead)
        lead.visitor_id = vid
        lead.name = _clip(data.get("name")) or lead.name
        lead.phone = _clip(data.get("phone"), 64) or lead.phone
        lead.email = _clip(data.get("email")) or lead.email
        extra = {k: data[k] for k in ("from", "to", "form", "href") if data.get(k)}
        if extra:
            lead.note = ", ".join(f"{k}: {_clip(v)}" for k, v in extra.items())
        lead.page_url = _clip(payload.get("url"), 1000)
        value = _parse_value(data.get("value"))
        if value:
            lead.value = value
            lead.status = "sale"
            lead.sale_at = utcnow()
        last = json.loads(visitor.last_touch or "{}")
        apply_touch(session, lead, touch or last, project.domain)
        session.commit()
        return {"ok": True, "lead_id": lead.id}

    return JSONResponse({"ok": False, "error": "unknown type"}, status_code=400)


# ---------- API для внешних систем (бронирования, оплаты, CRM) ----------


class LeadIn(BaseModel):
    external_id: str | None = None
    kind: str = "api"
    visitor_id: str | None = None
    created_at: datetime | None = None
    name: str = ""
    phone: str = ""
    email: str = ""
    note: str = ""
    status: str | None = None
    value: float | None = None
    gclid: str | None = None
    utm_source: str | None = None
    utm_medium: str | None = None
    utm_campaign: str | None = None
    utm_term: str | None = None
    utm_content: str | None = None


def project_by_secret(
    x_api_key: str = Header(default=""), session: Session = Depends(get_session)
) -> Project:
    project = session.scalar(select(Project).where(Project.secret_key == x_api_key)) if x_api_key else None
    if not project:
        raise HTTPException(status_code=401, detail="Неверный X-Api-Key")
    return project


@router.post("/api/v1/leads")
def upsert_lead(body: LeadIn, project: Project = Depends(project_by_secret), session: Session = Depends(get_session)):
    """Создать или обновить заявку/продажу. Повторный вызов с тем же external_id обновляет запись."""
    lead = None
    if body.external_id:
        lead = session.scalar(
            select(Lead).where(Lead.project_id == project.id, Lead.external_id == body.external_id)
        )
    is_new = lead is None
    if is_new:
        lead = Lead(
            project_id=project.id,
            external_id=body.external_id,
            kind=body.kind if body.kind in LEAD_KINDS else "api",
        )
        if body.created_at:
            ts = body.created_at
            lead.created_at = ts.astimezone(timezone.utc).replace(tzinfo=None) if ts.tzinfo else ts
        session.add(lead)
    for f in ("name", "phone", "email", "note"):
        if getattr(body, f):
            setattr(lead, f, getattr(body, f)[:200])
    if body.status:
        if body.status not in LEAD_STATUSES:
            raise HTTPException(status_code=422, detail=f"status: {', '.join(LEAD_STATUSES)}")
        lead.status = body.status
    if body.value is not None:
        lead.value = max(0.0, body.value)
        if body.value > 0 and not body.status:
            lead.status = "sale"
    if lead.status == "sale" and not lead.sale_at:
        lead.sale_at = utcnow()

    explicit = normalize_touch(
        {
            "gclid": body.gclid,
            "source": body.utm_source,
            "medium": body.utm_medium,
            "campaign": body.utm_campaign,
            "term": body.utm_term,
            "content": body.utm_content,
        }
    )
    touch = explicit
    if body.visitor_id:
        lead.visitor_id = body.visitor_id[:64]
        if not touch:
            visitor = session.get(Visitor, (project.id, lead.visitor_id))
            if visitor:
                touch = json.loads(visitor.last_touch or "{}")
    if touch or is_new:
        apply_touch(session, lead, touch, project.domain)
    session.commit()
    return {"ok": True, "id": lead.id, "channel": lead.channel, "campaign": lead.campaign_name}
