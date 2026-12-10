"""Applicazione web: dashboard interna dell'agenzia + pagine pubbliche di collegamento per i clienti."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import re
import threading
from datetime import date, timedelta

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from app.config import BASE_DIR, get_settings
from app.db import get_session, init_db, session_scope
from app.jobs import last_full_week, transport_for
from app.meta import oauth
from app.meta.catalog import FORMAT_LABELS, NOT_AVAILABLE
from app.meta.client import MetaAPIError
from app.models import Alert, Client, IgAccount, Media, MediaTags, OAuthState, Report, SyncRun, User, utcnow
from app.security import random_token, verify_password
from app.services import analytics as an
from app.services import charts, reports
from app.services.mailer import SendError, send_report
from app.services.render import env as jinja_env
from app.services.render import generate_pdf, render_report
from app.services.sync import connect_account, meta_today, sync_account
from app.services.tagging import CTAS, HOOK_TYPES, INTENTS, PEOPLE, STYLES, tag_client
from app.web.auth import LoginRequired, csrf_token, current_user, verify_csrf

log = logging.getLogger("alchimia.web")
s = get_settings()
app = FastAPI(title=s.app_name, docs_url=None, redoc_url=None)
app.add_middleware(SessionMiddleware, secret_key=s.secret_key, session_cookie="alchimia_session", same_site="lax",
                   https_only=s.base_url.startswith("https"), max_age=60 * 60 * 12)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "app" / "static")), name="static")

KIND_LABELS = {"daily_digest": "Riepilogo quotidiano", "weekly": "Settimanale", "monthly_client": "Mensile cliente",
               "monthly_internal": "Analisi interna mensile", "ped": "Raccomandazioni PED"}
STATUS_LABELS = {"internal": "Interno", "draft": "Bozza da approvare", "approved": "Approvato", "sent": "Inviato"}


@app.on_event("startup")
def _startup():
    init_db()
    if s.run_scheduler_in_web:
        from app.scheduler import build_scheduler
        sch = build_scheduler(background=True)
        sch.start()
        app.state.scheduler = sch
        log.info("Automazioni avviate nel processo web: %s", [j.id for j in sch.get_jobs()])


@app.exception_handler(LoginRequired)
async def _login_redirect(request: Request, exc: LoginRequired):
    return RedirectResponse(f"/login?next={request.url.path}", status_code=303)


def render(request: Request, name: str, status_code: int = 200, **ctx) -> HTMLResponse:
    tpl = jinja_env().get_template(name)
    ctx.update(request=request, csrf=csrf_token(request), KIND_LABELS=KIND_LABELS, STATUS_LABELS=STATUS_LABELS,
               FORMAT_LABELS=FORMAT_LABELS, flash=request.session.pop("flash", None))
    return HTMLResponse(tpl.render(**ctx), status_code=status_code)


def flash(request: Request, msg: str, kind: str = "ok"):
    request.session["flash"] = {"msg": msg, "kind": kind}


def slugify(name: str) -> str:
    s_ = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s_[:100] or "cliente"


# =================================================================== auth
@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request, next: str = "/"):
    return render(request, "login.html", next=next)


@app.post("/login", dependencies=[Depends(verify_csrf)])
def login(request: Request, email: str = Form(...), password: str = Form(...), next: str = Form("/"),
          db: Session = Depends(get_session)):
    user = db.scalar(select(User).where(User.email == email.strip().lower()))
    if not user or not verify_password(password, user.password_hash):
        flash(request, "Credenziali non valide", "error")
        return RedirectResponse("/login", status_code=303)
    request.session["uid"] = user.id
    return RedirectResponse(next if next.startswith("/") else "/", status_code=303)


@app.post("/logout", dependencies=[Depends(verify_csrf)])
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


@app.get("/healthz")
def healthz(db: Session = Depends(get_session)):
    last = db.scalar(select(SyncRun).where(SyncRun.job == "daily").order_by(SyncRun.started_at.desc()))
    return {"ok": True, "last_daily": last.started_at.isoformat() if last else None, "ai": s.ai_available}


# =================================================================== dashboard agenzia
@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request, user: User = Depends(current_user), db: Session = Depends(get_session)):
    today = meta_today()
    clients = db.scalars(select(Client).where(Client.active.is_(True)).order_by(Client.name)).all()
    health = []
    for c in clients:
        h = an.client_health(db, c, today)
        h["accounts"] = c.accounts
        h["alerts"] = db.scalar(select(func.count(Alert.id)).where(Alert.client_id == c.id, Alert.resolved.is_(False))) or 0
        h["spark"] = charts.sparkline(h["series_followers"]) if any(v is not None for v in h["series_followers"]) else ""
        health.append(h)
    alerts = db.scalars(select(Alert).where(Alert.resolved.is_(False)).order_by(Alert.created_at.desc()).limit(25)).all()
    digest = db.scalar(select(Report).where(Report.kind == "daily_digest").order_by(Report.period_start.desc()))
    pending = db.scalars(select(Report).where(Report.status == "draft").order_by(Report.created_at.desc())).all()
    recent_reports = db.scalars(select(Report).where(Report.kind != "daily_digest").order_by(Report.created_at.desc()).limit(8)).all()
    yday = reports.local_yesterday()
    yesterday_posts = [(c, reports.posts_of_day(db, c, yday)) for c in clients]
    best = []
    for c in clients:
        base = an.baseline_for(db, c, utcnow(), 90)
        for m in an.client_media(db, c, utcnow() - timedelta(days=7), utcnow() - timedelta(hours=24)):
            sc = an.score_content(m, base)
            if sc.composite:
                best.append((c, sc.as_dict()))
    best.sort(key=lambda x: -x[1]["composite"])
    peds = db.scalars(select(Report).where(Report.kind == "ped").order_by(Report.created_at.desc()).limit(5)).all()
    last_run = db.scalar(select(SyncRun).where(SyncRun.job == "daily").order_by(SyncRun.started_at.desc()))
    return render(request, "dashboard.html", user=user, health=health, alerts=alerts, digest=digest, pending=pending,
                  recent_reports=recent_reports, best=best[:6], peds=peds, last_run=last_run,
                  yesterday_posts=yesterday_posts, yday=yday,
                  clients_by_id={c.id: c for c in clients})


@app.post("/alerts/{alert_id}/resolve", dependencies=[Depends(verify_csrf)])
def resolve_alert(alert_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_session)):
    a = db.get(Alert, alert_id)
    if a:
        a.resolved = True
    return RedirectResponse(request.headers.get("referer", "/"), status_code=303)


@app.get("/compare", response_class=HTMLResponse)
def compare(request: Request, user: User = Depends(current_user), db: Session = Depends(get_session)):
    today = meta_today()
    clients = db.scalars(select(Client).where(Client.active.is_(True)).order_by(Client.name)).all()
    rows = [an.client_health(db, c, today) for c in clients]
    return render(request, "compare.html", user=user, rows=rows)


# =================================================================== clienti
@app.get("/clients", response_class=HTMLResponse)
def clients_list(request: Request, q: str = "", user: User = Depends(current_user), db: Session = Depends(get_session)):
    today = meta_today()
    rows = []
    for c in db.scalars(select(Client).order_by(Client.active.desc(), Client.name)).all():
        if q and q.lower() not in c.name.lower() and not any(q.lower().lstrip("@") in (a.username or "").lower() for a in c.accounts):
            continue
        h = an.client_health(db, c, today)
        h["client"] = c
        h["spark"] = charts.sparkline(h["series_reach"], width=160, height=40) if any(v is not None for v in h["series_reach"]) else ""
        h["alerts"] = db.scalar(select(func.count(Alert.id)).where(Alert.client_id == c.id, Alert.resolved.is_(False))) or 0
        rows.append(h)
    return render(request, "clients.html", user=user, rows=rows, q=q)


@app.get("/clients/new", response_class=HTMLResponse)
def client_new_form(request: Request, user: User = Depends(current_user)):
    return render(request, "client_form.html", user=user, c=None)


def _apply_client_form(c: Client, form) -> None:
    for f in ("name", "sector", "positioning", "target_audience", "tone_of_voice", "goals", "avoid", "competitors",
              "notes", "report_recipients", "brand_color"):
        if f in form:
            setattr(c, f, str(form.get(f) or "").strip())
    c.content_pillars = [p.strip() for p in str(form.get("content_pillars") or "").split("\n") if p.strip()]
    try:
        c.weekly_posts_target = max(1, min(21, int(str(form.get("weekly_posts_target") or "3"))))
    except ValueError:
        c.weekly_posts_target = 3


@app.post("/clients/new", dependencies=[Depends(verify_csrf)])
async def client_create(request: Request, user: User = Depends(current_user), db: Session = Depends(get_session)):
    form = await request.form()
    name = str(form.get("name") or "").strip()
    if not name:
        flash(request, "Il nome del cliente è obbligatorio", "error")
        return RedirectResponse("/clients/new", status_code=303)
    slug = slugify(name)
    n = 1
    while db.scalar(select(Client).where(Client.slug == slug)):
        n += 1
        slug = f"{slugify(name)}-{n}"
    c = Client(name=name, slug=slug)
    _apply_client_form(c, form)
    db.add(c)
    db.flush()
    flash(request, f"Cliente «{c.name}» creato. Genera il link di collegamento e invialo al cliente.")
    return RedirectResponse(f"/clients/{c.id}", status_code=303)


@app.get("/clients/{client_id}/edit", response_class=HTMLResponse)
def client_edit_form(client_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_session)):
    c = db.get(Client, client_id) or _404()
    return render(request, "client_form.html", user=user, c=c)


@app.post("/clients/{client_id}/edit", dependencies=[Depends(verify_csrf)])
async def client_update(client_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_session)):
    c = db.get(Client, client_id) or _404()
    form = await request.form()
    _apply_client_form(c, form)
    c.active = form.get("active") == "on"
    flash(request, "Profilo cliente aggiornato")
    return RedirectResponse(f"/clients/{c.id}", status_code=303)


def _404():
    raise HTTPException(404, "Non trovato")


@app.get("/clients/{client_id}", response_class=HTMLResponse)
def client_page(client_id: int, request: Request, days: int = 30, user: User = Depends(current_user),
                db: Session = Depends(get_session)):
    c = db.get(Client, client_id) or _404()
    days = days if days in (7, 30, 90, 180, 365) else 30
    today = meta_today()
    end = today - timedelta(days=1)
    start = end - timedelta(days=days - 1)
    cur = an.period_summary(db, c, start, end)
    prev = an.period_summary(db, c, start - timedelta(days=days), start - timedelta(days=1))
    deltas = an.compare_summaries(cur, prev)
    ser = cur["series"]
    prev_ser = prev["series"]
    ch = {
        "followers": charts.line_chart(ser["days"], [("Follower", ser["followers_total"])], title="Follower totali", zero_base=False),
        "reach": charts.line_chart(ser["days"], [("Copertura", ser["reach"])], title="Copertura giornaliera",
                                   prev_series=("Periodo precedente", prev_ser["reach"][-len(ser["days"]):]) if prev_ser["days"] else None),
        "views": charts.line_chart(ser["days"], [("Visualizzazioni", ser["views"])], title="Visualizzazioni giornaliere",
                                   prev_series=("Periodo precedente", prev_ser["views"][-len(ser["days"]):]) if prev_ser["days"] else None),
        "interactions": charts.line_chart(ser["days"], [("Interazioni", ser["total_interactions"])], title="Interazioni giornaliere"),
        "growth": charts.line_chart(ser["days"], [("Nuovi follower", ser["new_followers"])], title="Nuovi follower al giorno"),
    }
    base = an.baseline_for(db, c, utcnow(), 90)
    if base.n < 5:
        base = an.build_baseline(an.client_media(db, c, utcnow() - timedelta(days=120)))
    media = an.client_media(db, c, utcnow() - timedelta(days=max(days, 30)), include_stories=True)
    scores = [an.score_content(m, base) for m in media]
    contents = [sc.as_dict() for sc in scores]
    hist_scores = [an.score_content(m, base) for m in an.client_media(db, c, utcnow() - timedelta(days=150))]
    patterns = an.learn_patterns(hist_scores)[:12]
    fmt_perf = an.group_performance([x for x in hist_scores if x.media.format != "STORY"], "format")
    fmt_chart = charts.bar_chart([(f"{r['value']} (n={r['n']})", r["visibilita"]) for r in fmt_perf],
                                 title="Visibilità per formato (indice, 100 = norma del cliente)", reference=100, reference_label="norma")
    fmt_chart_int = charts.bar_chart([(f"{r['value']} (n={r['n']})", r["interesse"]) for r in fmt_perf],
                                     title="Interesse per formato: salvataggi + condivisioni (indice)", reference=100, reference_label="norma")
    roles = an.content_roles(hist_scores)
    alerts = db.scalars(select(Alert).where(Alert.client_id == c.id, Alert.resolved.is_(False)).order_by(Alert.created_at.desc())).all()
    reps = db.scalars(select(Report).where(Report.client_id == c.id).order_by(Report.period_start.desc(), Report.id.desc()).limit(30)).all()
    runs = db.scalars(select(SyncRun).where(SyncRun.account_id.in_([a.id for a in c.accounts] or [0]))
                      .order_by(SyncRun.started_at.desc()).limit(8)).all()
    connect_url = f"{s.base_url.rstrip('/')}/connect/{c.connect_token}" if c.connect_token and c.connect_token_expires_at and c.connect_token_expires_at > utcnow() else None
    all_clients = db.scalars(select(Client).order_by(Client.name)).all()
    return render(request, "client.html", user=user, c=c, days=days, all_clients=all_clients, cur=cur, prev=prev, deltas=deltas, ch=ch,
                  contents=contents, patterns=patterns, fmt_chart=fmt_chart, fmt_chart_int=fmt_chart_int, fmt_perf=fmt_perf,
                  roles=roles, alerts=alerts, reps=reps, runs=runs, connect_url=connect_url, base=base,
                  media_by_id={m.id: m for m in media}, start=start, end=end, NOT_AVAILABLE=NOT_AVAILABLE,
                  week_default=last_full_week(today), month_default=(today.replace(day=1) - timedelta(days=1)).replace(day=1))


@app.post("/clients/{client_id}/connect-link", dependencies=[Depends(verify_csrf)])
def client_connect_link(client_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_session)):
    c = db.get(Client, client_id) or _404()
    c.connect_token = random_token(24)
    c.connect_token_expires_at = utcnow() + timedelta(days=14)
    flash(request, "Link di collegamento generato (valido 14 giorni). Invialo al cliente.")
    return RedirectResponse(f"/clients/{c.id}#collegamento", status_code=303)


_sync_lock = threading.Lock()


@app.post("/clients/{client_id}/sync", dependencies=[Depends(verify_csrf)])
def client_sync(client_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_session)):
    c = db.get(Client, client_id) or _404()
    if not _sync_lock.acquire(blocking=False):
        flash(request, "Una sincronizzazione è già in corso", "error")
        return RedirectResponse(f"/clients/{c.id}", status_code=303)
    try:
        msgs = []
        for acc in c.accounts:
            r = sync_account(db, acc, transport=transport_for(acc))
            msgs.append(f"@{acc.username}: {r.status} ({r.api_calls} chiamate)")
        n = tag_client(db, c, limit=60)
        flash(request, "Aggiornamento completato. " + "; ".join(msgs) + f". {n} contenuti classificati.")
    finally:
        _sync_lock.release()
    return RedirectResponse(f"/clients/{c.id}", status_code=303)


@app.post("/clients/{client_id}/accounts/{account_id}/pause", dependencies=[Depends(verify_csrf)])
def account_pause(client_id: int, account_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_session)):
    acc = db.get(IgAccount, account_id)
    if not acc or acc.client_id != client_id:
        _404()
    acc.status = "connected" if acc.status == "paused" else "paused"
    return RedirectResponse(f"/clients/{client_id}", status_code=303)


@app.post("/clients/{client_id}/accounts/{account_id}/delete", dependencies=[Depends(verify_csrf)])
def account_delete(client_id: int, account_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_session)):
    acc = db.get(IgAccount, account_id)
    if not acc or acc.client_id != client_id:
        _404()
    db.delete(acc)
    flash(request, "Account scollegato e dati eliminati")
    return RedirectResponse(f"/clients/{client_id}", status_code=303)


@app.post("/clients/{client_id}/reports/generate", dependencies=[Depends(verify_csrf)])
def client_generate_report(client_id: int, request: Request, kind: str = Form(...), period: str = Form(...),
                           period_end: str = Form(""), include_campaigns: str = Form(""),
                           user: User = Depends(current_user), db: Session = Depends(get_session)):
    c = db.get(Client, client_id) or _404()
    camp = include_campaigns == "on"
    try:
        d = date.fromisoformat(period if len(period) > 7 else period + "-01")
    except ValueError:
        flash(request, "Periodo non valido", "error")
        return RedirectResponse(f"/clients/{c.id}", status_code=303)
    tag_client(db, c, limit=80)
    d_end = None
    if period_end:
        try:
            d_end = date.fromisoformat(period_end)
        except ValueError:
            d_end = None
    if kind == "monthly_client" and d_end and d_end < d:
        flash(request, "La data di fine deve essere successiva alla data di inizio", "error")
        return RedirectResponse(f"/clients/{c.id}", status_code=303)
    builders = {"weekly": lambda: reports.build_weekly(db, c, d - timedelta(days=d.weekday())),
                "monthly_client": (lambda: reports.build_client_report(db, c, d, d_end, include_campaigns=camp)) if d_end
                else (lambda: reports.build_monthly_client(db, c, d, include_campaigns=camp)),
                "monthly_internal": lambda: reports.build_monthly_internal(db, c, d),
                "ped": lambda: reports.build_ped(db, c, d)}
    if kind not in builders:
        _404()
    rep = builders[kind]()
    db.flush()
    flash(request, f"Report generato ({'analisi AI' if rep.narrative_source == 'ai' else 'analisi a regole: AI non configurata'})")
    return RedirectResponse(f"/reports/{rep.id}", status_code=303)


# =================================================================== contenuti
@app.get("/media/{media_id}", response_class=HTMLResponse)
def media_page(media_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_session)):
    m = db.get(Media, media_id) or _404()
    c = m.account.client
    base = an.baseline_for(db, c, m.timestamp + timedelta(hours=48), 90)
    sc = an.score_content(m, base).as_dict()
    peers = an.client_media(db, c, m.timestamp - timedelta(days=120), m.timestamp + timedelta(seconds=1))
    comps = {k: an.compare_recent_post(m, peers, k) for k in ("reach", "views", "saved", "shares")}
    snaps = m.snapshots
    curve = charts.line_chart([f"{sn.age_hours:.0f}h" for sn in snaps], [("Copertura", [sn.values.get("reach") for sn in snaps])],
                              title="Crescita della copertura nel tempo (ore dalla pubblicazione)") if len(snaps) > 1 else ""
    return render(request, "media.html", user=user, m=m, c=c, sc=sc, comps=comps, curve=curve, base=base,
                  INTENTS=INTENTS, HOOK_TYPES=HOOK_TYPES, STYLES=STYLES, PEOPLE=PEOPLE, CTAS=CTAS)


@app.post("/media/{media_id}/tags", dependencies=[Depends(verify_csrf)])
async def media_tags(media_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_session)):
    m = db.get(Media, media_id) or _404()
    form = await request.form()
    t = m.tags or MediaTags(media_id=m.id)
    for f in ("topic", "pillar", "intent", "hook_text", "hook_type", "communication_style", "people_presence", "cta_type", "cta_text"):
        setattr(t, f, str(form.get(f) or "").strip())
    t.source = "manual"
    t.confidence = 1.0
    if m.tags is None:
        db.add(t)
    dur = str(form.get("duration_sec") or "").replace(",", ".").strip()
    m.duration_sec = float(dur) if dur else None
    flash(request, "Classificazione salvata (manuale: non verrà sovrascritta dall'AI)")
    return RedirectResponse(f"/media/{m.id}", status_code=303)


@app.get("/media-files/{name}")
def media_file(name: str, user: User = Depends(current_user)):
    if not re.fullmatch(r"[A-Za-z0-9_\-]+\.(jpg|png)", name):
        _404()
    p = s.media_dir / name
    if not p.exists():
        _404()
    return FileResponse(p, headers={"Cache-Control": "private, max-age=86400"})


# =================================================================== report
@app.get("/reports", response_class=HTMLResponse)
def reports_list(request: Request, kind: str = "", status: str = "", client_id: int = 0, user: User = Depends(current_user),
                 db: Session = Depends(get_session)):
    q = select(Report).order_by(Report.created_at.desc())
    if kind:
        q = q.where(Report.kind == kind)
    if status:
        q = q.where(Report.status == status)
    if client_id:
        q = q.where(Report.client_id == client_id)
    reps = db.scalars(q.limit(200)).all()
    clients = db.scalars(select(Client).order_by(Client.name)).all()
    return render(request, "reports_list.html", user=user, reps=reps, kind=kind, status=status, client_id=client_id, clients=clients)


@app.get("/reports/{report_id}", response_class=HTMLResponse)
def report_page(report_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_session)):
    rep = db.get(Report, report_id) or _404()
    return render(request, "report_view.html", user=user, rep=rep)


@app.get("/reports/{report_id}/html", response_class=HTMLResponse)
def report_html(report_id: int, user: User = Depends(current_user), db: Session = Depends(get_session)):
    rep = db.get(Report, report_id) or _404()
    return HTMLResponse(render_report(rep, thumb_base="/media-files/"))


@app.get("/reports/{report_id}/pdf")
def report_pdf(report_id: int, user: User = Depends(current_user), db: Session = Depends(get_session)):
    rep = db.get(Report, report_id) or _404()
    path = generate_pdf(rep)
    return FileResponse(path, media_type="application/pdf", filename=path.name)


@app.post("/reports/{report_id}/notes", dependencies=[Depends(verify_csrf)])
async def report_notes(report_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_session)):
    rep = db.get(Report, report_id) or _404()
    if rep.status in ("approved", "sent"):
        flash(request, "Report già approvato: non modificabile", "error")
        return RedirectResponse(f"/reports/{rep.id}", status_code=303)
    form = await request.form()
    rep.agency_notes = str(form.get("agency_notes") or "")
    # modifiche ai testi narrativi (campi stringa di primo livello)
    narr = dict(rep.narrative or {})
    for k, v in form.items():
        if k.startswith("narr__"):
            key = k[6:]
            if isinstance(narr.get(key), str):
                narr[key] = str(v)
            elif isinstance(narr.get(key), list) and all(isinstance(x, str) for x in narr[key]):
                narr[key] = [line.strip() for line in str(v).split("\n") if line.strip()]
    rep.narrative = narr
    flash(request, "Modifiche salvate")
    return RedirectResponse(f"/reports/{rep.id}", status_code=303)


@app.post("/reports/{report_id}/approve", dependencies=[Depends(verify_csrf)])
def report_approve(report_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_session)):
    rep = db.get(Report, report_id) or _404()
    if rep.status != "draft":
        flash(request, "Solo i report in bozza possono essere approvati", "error")
    else:
        rep.status, rep.approved_by, rep.approved_at = "approved", user.email, utcnow()
        generate_pdf(rep)
        flash(request, "Report approvato: ora può essere inviato al cliente")
    return RedirectResponse(f"/reports/{rep.id}", status_code=303)


@app.post("/reports/{report_id}/send", dependencies=[Depends(verify_csrf)])
def report_send(report_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_session)):
    rep = db.get(Report, report_id) or _404()
    recipients = [e.strip() for e in (rep.client.report_recipients if rep.client else "").split(",") if e.strip()]
    try:
        send_report(rep, recipients)
        flash(request, f"Report inviato a {', '.join(recipients)}")
    except SendError as e:
        flash(request, str(e), "error")
    except OSError as e:
        flash(request, f"Invio non riuscito: {e}", "error")
    return RedirectResponse(f"/reports/{rep.id}", status_code=303)


@app.post("/reports/{report_id}/mark-sent", dependencies=[Depends(verify_csrf)])
def report_mark_sent(report_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_session)):
    rep = db.get(Report, report_id) or _404()
    if rep.status != "approved":
        flash(request, "Il report deve essere approvato prima dell'invio", "error")
    else:
        rep.status, rep.sent_at, rep.sent_to = "sent", utcnow(), "invio manuale"
    return RedirectResponse(f"/reports/{rep.id}", status_code=303)


@app.post("/reports/{report_id}/regenerate", dependencies=[Depends(verify_csrf)])
def report_regenerate(report_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_session)):
    rep = db.get(Report, report_id) or _404()
    if rep.status in ("approved", "sent"):
        flash(request, "Report approvato/inviato: non rigenerabile", "error")
        return RedirectResponse(f"/reports/{rep.id}", status_code=303)
    c = rep.client
    if rep.kind == "daily_digest":
        new = reports.build_daily_digest(db, rep.period_start)
    elif rep.kind == "weekly":
        new = reports.build_weekly(db, c, rep.period_start)
    elif rep.kind == "monthly_client":
        new = reports.build_client_report(db, c, rep.period_start, rep.period_end,
                                          include_campaigns=bool((rep.data or {}).get("campaigns_placeholder")))
    elif rep.kind == "monthly_internal":
        new = reports.build_monthly_internal(db, c, rep.period_start)
    else:
        new = reports.build_ped(db, c, (rep.period_start - timedelta(days=1)).replace(day=1))
    flash(request, "Report rigenerato")
    return RedirectResponse(f"/reports/{new.id}", status_code=303)


# =================================================================== sistema
@app.get("/system", response_class=HTMLResponse)
def system_page(request: Request, user: User = Depends(current_user), db: Session = Depends(get_session)):
    runs = db.scalars(select(SyncRun).order_by(SyncRun.started_at.desc()).limit(80)).all()
    accounts = db.scalars(select(IgAccount).order_by(IgAccount.username)).all()
    return render(request, "system.html", user=user, runs=runs, accounts=accounts, NOT_AVAILABLE=NOT_AVAILABLE,
                  oauth_redirect=s.oauth_redirect_uri)


# =================================================================== collegamento cliente (pubblico)
def _valid_connect(db: Session, token: str) -> Client:
    c = db.scalar(select(Client).where(Client.connect_token == token))
    if not c or not c.connect_token_expires_at or c.connect_token_expires_at < utcnow():
        raise HTTPException(404, "Link non valido o scaduto. Chiedi all'agenzia un nuovo link.")
    return c


@app.get("/connect/{token}", response_class=HTMLResponse)
def connect_page(token: str, request: Request, db: Session = Depends(get_session)):
    c = _valid_connect(db, token)
    return render(request, "connect.html", c=c, token=token, configured=bool(s.meta_app_id and s.meta_app_secret))


@app.get("/connect/{token}/start")
def connect_start(token: str, db: Session = Depends(get_session)):
    c = _valid_connect(db, token)
    if not (s.meta_app_id and s.meta_app_secret):
        raise HTTPException(503, "Integrazione Meta non ancora configurata dall'agenzia.")
    st = OAuthState(state=random_token(32), client_id=c.id)
    db.add(st)
    return RedirectResponse(oauth.authorize_url(st.state), status_code=303)


@app.get("/oauth/instagram/callback", response_class=HTMLResponse)
def oauth_callback(request: Request, code: str = "", state: str = "", error: str = "", error_description: str = "",
                   db: Session = Depends(get_session)):
    st = db.scalar(select(OAuthState).where(OAuthState.state == state)) if state else None
    if error:
        return render(request, "connect_done.html", ok=False, msg=f"Autorizzazione annullata: {error_description or error}", status_code=400)
    if not st or st.used or utcnow() - st.created_at > timedelta(minutes=30):
        return render(request, "connect_done.html", ok=False, msg="Sessione di collegamento non valida o scaduta: riapri il link ricevuto.", status_code=400)
    st.used = True
    client = db.get(Client, st.client_id)
    try:
        tr = _meta_transport()
        short = oauth.exchange_code(code, transport=tr)
        long = oauth.exchange_long_lived(short.access_token, transport=tr)
        long.permissions = short.permissions
        long.user_id = short.user_id
        acc = connect_account(db, client, long, transport=tr)
        db.commit()
    except (MetaAPIError, ValueError) as e:
        log.warning("OAuth callback fallita: %s", e)
        return render(request, "connect_done.html", ok=False, msg=f"Collegamento non riuscito: {e}", status_code=400)
    missing = [p for p in ("instagram_business_basic", "instagram_business_manage_insights") if acc.granted_scopes and p not in acc.granted_scopes]
    # primo import in background: la pagina risponde subito
    threading.Thread(target=_first_sync, args=(acc.id,), daemon=True).start()
    return render(request, "connect_done.html", ok=True, username=acc.username, client=client, missing=missing,
                  msg="Account collegato correttamente. L'agenzia riceverà i dati entro pochi minuti.")


def _meta_transport():
    """Transport HTTP verso Meta: None = rete reale. Sostituito nei test con il simulatore."""
    return None


def _first_sync(account_id: int):
    try:
        with session_scope() as db:
            acc = db.get(IgAccount, account_id)
            if acc:
                sync_account(db, acc)
                tag_client(db, acc.client, limit=120)
    except Exception:  # noqa: BLE001
        log.exception("Primo import fallito per account %s", account_id)


# =================================================================== callback richiesti da Meta (App Review)
def _parse_signed_request(sr: str) -> dict | None:
    try:
        sig_b64, payload_b64 = sr.split(".", 1)
        pad = lambda x: x + "=" * (-len(x) % 4)  # noqa: E731
        sig = base64.urlsafe_b64decode(pad(sig_b64))
        payload = base64.urlsafe_b64decode(pad(payload_b64))
        expected = hmac.new(s.meta_app_secret.encode(), payload_b64.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(sig, expected):
            return None
        return json.loads(payload)
    except (ValueError, json.JSONDecodeError):
        return None


@app.post("/meta/deauthorize")
async def meta_deauthorize(request: Request, db: Session = Depends(get_session)):
    form = await request.form()
    data = _parse_signed_request(str(form.get("signed_request", "")))
    if not data:
        raise HTTPException(400, "signed_request non valido")
    acc = db.scalar(select(IgAccount).where(IgAccount.ig_user_id == str(data.get("user_id"))))
    if acc:
        acc.status = "needs_reauth"
        acc.status_message = "Il cliente ha revocato l'autorizzazione dall'app Instagram."
        db.add(Alert(client_id=acc.client_id, account_id=acc.id, kind="token", severity="critical",
                     message=f"@{acc.username}: autorizzazione revocata dal cliente", dedupe_key=f"deauth:{acc.id}"))
    return Response(status_code=200)


@app.post("/meta/data-deletion")
async def meta_data_deletion(request: Request, db: Session = Depends(get_session)):
    form = await request.form()
    data = _parse_signed_request(str(form.get("signed_request", "")))
    if not data:
        raise HTTPException(400, "signed_request non valido")
    code = random_token(10)
    acc = db.scalar(select(IgAccount).where(IgAccount.ig_user_id == str(data.get("user_id"))))
    if acc:
        db.delete(acc)  # elimina token, metriche e contenuti (cascade)
    return JSONResponse({"url": f"{s.base_url.rstrip('/')}/privacy#cancellazione", "confirmation_code": code})


@app.get("/privacy", response_class=HTMLResponse)
def privacy(request: Request):
    return render(request, "privacy.html")


# =================================================================== Business Manager (System User)
from app.models import BusinessConnection  # noqa: E402
from app.services import business as bm  # noqa: E402


def _bm_transport(conn: BusinessConnection | None = None):
    if conn is not None and conn.is_demo:
        from app.meta.simulator import GraphSimulator
        return GraphSimulator.shared().transport()
    return _meta_transport()


@app.get("/business", response_class=HTMLResponse)
def business_page(request: Request, user: User = Depends(current_user), db: Session = Depends(get_session)):
    conns = db.scalars(select(BusinessConnection).order_by(BusinessConnection.id)).all()
    clients = db.scalars(select(Client).order_by(Client.name)).all()
    return render(request, "business.html", user=user, conns=conns, clients=clients, required=bm.REQUIRED_PERMISSIONS)


@app.post("/business/connect", dependencies=[Depends(verify_csrf)])
def business_connect(request: Request, token: str = Form(...), name: str = Form(""), user: User = Depends(current_user),
                     db: Session = Depends(get_session)):
    if not user.is_admin:
        flash(request, "Solo un amministratore può collegare il Business Manager", "error")
        return RedirectResponse("/business", status_code=303)
    token = token.strip()
    try:
        conn = bm.save_connection(db, token, name.strip(), transport=_bm_transport())
        res = bm.sync_connection(db, conn, transport=_bm_transport(conn))
    except MetaAPIError as e:
        flash(request, f"Token non accettato da Meta: {e.message}", "error")
        return RedirectResponse("/business", status_code=303)
    if "error" in res:
        flash(request, res["error"], "error")
    else:
        flash(request, f"Business Manager collegato: {res['found']} account Instagram trovati, {len(res['created'])} nuovi clienti creati. "
                       "Il primo import dei dati avviene ora in background.")
        db.commit()  # gli account devono essere salvati prima che il thread di import li legga
        threading.Thread(target=_sync_connection_accounts, args=(conn.id,), daemon=True).start()
    return RedirectResponse("/business", status_code=303)


@app.post("/business/{conn_id}/refresh", dependencies=[Depends(verify_csrf)])
def business_refresh(conn_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_session)):
    conn = db.get(BusinessConnection, conn_id) or _404()
    res = bm.sync_connection(db, conn, transport=_bm_transport(conn))
    if "error" in res:
        flash(request, res["error"], "error")
    else:
        flash(request, f"{res['found']} account trovati · nuovi: {', '.join(res['created']) or 'nessuno'} · "
                       f"rimossi: {', '.join(res['removed']) or 'nessuno'}. I dati vengono aggiornati in background.")
        db.commit()  # gli account devono essere salvati prima che il thread di import li legga
        threading.Thread(target=_sync_connection_accounts, args=(conn.id,), daemon=True).start()
    return RedirectResponse("/business", status_code=303)


@app.post("/business/accounts/{account_id}/assign", dependencies=[Depends(verify_csrf)])
def business_assign(account_id: int, request: Request, client_id: int = Form(...), user: User = Depends(current_user),
                    db: Session = Depends(get_session)):
    """Sposta un account trovato nel BM su un cliente esistente (es. un cliente con più profili)."""
    acc = db.get(IgAccount, account_id) or _404()
    target = db.get(Client, client_id) or _404()
    old = acc.client
    acc.client_id = target.id
    db.flush()
    if old and old.id != target.id and not old.accounts and "Creato automaticamente" in (old.notes or ""):
        db.delete(old)  # cliente creato in automatico rimasto vuoto
    flash(request, f"@{acc.username} assegnato a {target.name}")
    return RedirectResponse("/business", status_code=303)


@app.post("/business/{conn_id}/delete", dependencies=[Depends(verify_csrf)])
def business_delete(conn_id: int, request: Request, user: User = Depends(current_user), db: Session = Depends(get_session)):
    conn = db.get(BusinessConnection, conn_id) or _404()
    for acc in conn.accounts:
        acc.status, acc.status_message = "needs_reauth", "Collegamento Business Manager rimosso."
    db.delete(conn)
    flash(request, "Collegamento rimosso (i dati storici restano)")
    return RedirectResponse("/business", status_code=303)


def _sync_connection_accounts(conn_id: int):
    """Import iniziale in background: un account alla volta, ogni esito (anche un errore imprevisto) finisce nel log."""
    import traceback

    from app.jobs import transport_for
    with session_scope() as db:
        conn = db.get(BusinessConnection, conn_id)
        todo = [a.id for a in (conn.accounts if conn else []) if a.status == "connected" and a.last_synced_at is None]
    for acc_id in todo:
        with session_scope() as db:  # traccia visibile subito in Sistema
            acc = db.get(IgAccount, acc_id)
            marker = SyncRun(account_id=acc_id, job="import_iniziale", message=f"Import di @{acc.username} in corso…")
            db.add(marker)
            db.flush()
            marker_id = marker.id
        try:
            with session_scope() as db:
                acc = db.get(IgAccount, acc_id)
                run = sync_account(db, acc, transport=transport_for(acc))
                status, msg = run.status, run.message
            with session_scope() as db:
                tag_client(db, db.get(IgAccount, acc_id).client, limit=120)
        except Exception as e:  # noqa: BLE001
            log.exception("Import iniziale fallito per account %s", acc_id)
            tb = traceback.format_exc().strip().splitlines()
            status, msg = "error", f"{e.__class__.__name__}: {e} · {' | '.join(tb[-4:])}"
            with session_scope() as db:
                acc = db.get(IgAccount, acc_id)
                db.add(Alert(client_id=acc.client_id, account_id=acc_id, kind="sync_error", severity="critical",
                             message=f"@{acc.username}: import non riuscito ({e.__class__.__name__}). Dettagli in Sistema.",
                             dedupe_key=f"import:{acc_id}:{utcnow():%Y%m%d%H}"))
        with session_scope() as db:
            m = db.get(SyncRun, marker_id)
            m.status, m.finished_at = status, utcnow()
            m.message = (msg or "")[:2000]
