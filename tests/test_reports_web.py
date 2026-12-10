import base64
import hashlib
import hmac
import json
import re
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import jobs
from app.models import IgAccount, Media, Report, User
from app.security import hash_password
from app.services import ai, reports
from app.services.mailer import SendError, send_report
from app.services.render import generate_pdf, render_report
from app.services.sync import meta_today


def _prev_month():
    return (meta_today().replace(day=1) - timedelta(days=1)).replace(day=1)


def test_weekly_report_has_all_sections(db, demo_client, sim):
    rep = reports.build_weekly(db, demo_client, jobs.last_full_week(meta_today()), transport=sim.transport())
    assert rep.status == "internal" and rep.narrative_source == "rules"
    n = rep.narrative
    assert len(n["idee_contenuto"]) >= 3 and len(n["format_da_replicare"]) >= 2 and n["suggerimento_strategia"]
    assert rep.data["summary"]["reach_is_deduplicated"]
    html = render_report(rep)
    for sec in ("A · Andamento generale", "B · Analisi dei singoli contenuti", "C · Classifica", "D · Analisi strategica", "E · Consigli operativi"):
        assert sec in html


def test_monthly_client_is_draft_and_pdf(db, demo_client, sim):
    rep = reports.build_monthly_client(db, demo_client, _prev_month(), transport=sim.transport())
    assert rep.status == "draft"
    html = render_report(rep)
    for part in ("Report social", "Sintesi", "costanza di pubblicazione", "Reel e post", "contenuti migliori", "pubblico",
                 "Cosa ha funzionato e dove crescere", "Prossimi passi"):
        assert part in html, part
    assert html.count('class="slide') == 9  # 8 slide + pubblico (il simulatore fornisce i dati demografici)
    path = generate_pdf(rep)
    assert path.read_bytes()[:4] == b"%PDF" and path.stat().st_size > 20_000
    with pytest.raises(SendError):
        send_report(rep, ["cliente@example.com"])  # non approvato -> non inviabile


def test_custom_period_client_report(db, demo_client, sim):
    end = meta_today() - timedelta(days=1)
    start = end - timedelta(days=69)
    rep = reports.build_client_report(db, demo_client, start, end, transport=sim.transport())
    d = rep.data
    assert rep.status == "draft" and len(d["weeks"]) >= 10 and d["posts_count"] > 0
    assert d["reel_views"] and d["top_reach"] and d["audience"]["country"][0]["label"] == "Italia"
    assert len(rep.narrative["proposte"]) == 6 and rep.narrative["titolo_sintesi"]


def test_approved_report_is_never_overwritten(db, demo_client, sim):
    rep = reports.build_monthly_client(db, demo_client, _prev_month(), transport=sim.transport())
    rep.status = "approved"
    rep.narrative = {**rep.narrative, "titolo_sintesi": "TESTO APPROVATO"}
    db.flush()
    again = reports.build_monthly_client(db, demo_client, _prev_month(), transport=sim.transport())
    assert again.id == rep.id and again.narrative["titolo_sintesi"] == "TESTO APPROVATO"


def test_ped_and_internal(db, demo_client):
    ped = reports.build_ped(db, demo_client, _prev_month())
    d = ped.narrative["distribuzione"]
    assert d["reel_pct"] + d["caroselli_pct"] + d["post_pct"] == 100
    assert ped.period_start > _prev_month()  # riferito al mese successivo
    internal = reports.build_monthly_internal(db, demo_client, _prev_month())
    assert internal.narrative["cosa_funziona"]
    assert "Prestazioni per caratteristica" in render_report(internal)
    generate_pdf(ped)


def test_daily_digest_comments(db, demo_client):
    rep = reports.build_daily_digest(db, meta_today() - timedelta(days=1))
    assert rep.narrative["clienti"][0]["commento"]
    assert "Riepilogo operativo" in render_report(rep)


def test_ai_narrative_used_when_available(db, demo_client, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "anthropic_api_key", "sk-test")
    seen = {}

    def fake_generate(schema, system, content, **kw):
        seen["system"] = system
        seen["text"] = content[0]["text"]
        return schema.model_validate({
            "sintesi": "AI", "commenti_contenuti": [], "perche_hanno_funzionato": ["x"], "perche_hanno_funzionato_meno": [],
            "argomenti_da_riprendere": [], "format_da_replicare": ["a", "b"], "contenuti_da_modificare": [], "nuove_idee_da_testare": [],
            "idee_contenuto": [{"titolo": t, "formato": "Reel", "hook": "h", "descrizione": "d", "obiettivo": "visibilita", "motivazione": "m"} for t in "abc"],
            "suggerimento_strategia": "s"})
    monkeypatch.setattr(ai, "generate", fake_generate)
    rep = reports.build_weekly(db, demo_client, jobs.last_full_week(meta_today()), fetch=False)
    assert rep.narrative_source == "ai" and rep.narrative["sintesi"] == "AI"
    assert "Cliente Test" in seen["text"] and "Pilastri editoriali" in seen["text"]  # profilo cliente passato al modello

    def failing(*a, **k):
        raise ai.AIUnavailable("down")
    monkeypatch.setattr(ai, "generate", failing)
    rep2 = reports.build_ped(db, demo_client, _prev_month())
    assert rep2.narrative_source == "rules"  # degradazione controllata


def test_guardrails_in_ai_prompt():
    assert "Usa SOLO i numeri presenti" in ai.GUARDRAILS and "causalità" in ai.GUARDRAILS


def test_jobs_end_to_end(db, demo_client):
    db.commit()
    res = jobs.run_daily(db)
    assert res["sync"]["ok"] == 1
    assert jobs.run_weekly(db)
    ids = jobs.run_monthly(db)
    kinds = {db.get(Report, i).kind: db.get(Report, i).status for i in ids}
    assert kinds == {"monthly_client": "draft", "monthly_internal": "internal", "ped": "internal"}


def test_token_refresh_job(db, demo_client):
    from app.models import utcnow
    acc = demo_client.accounts[0]
    acc.token_expires_at = utcnow() + timedelta(days=3)
    acc.token_refreshed_at = utcnow() - timedelta(days=50)
    out = jobs.refresh_tokens(db)
    assert out["refreshed"] == 1 and acc.token_expires_at > utcnow() + timedelta(days=50)


# ------------------------------------------------------------------ web
@pytest.fixture
def web(db, demo_client):
    from app.main import app
    db.add(User(email="team@alchimia.test", password_hash=hash_password("password-sicura-1")))
    db.commit()
    c = TestClient(app)
    page = c.get("/login")
    csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    r = c.post("/login", data={"email": "team@alchimia.test", "password": "password-sicura-1", "csrf": csrf, "next": "/"}, follow_redirects=False)
    assert r.status_code == 303
    c.csrf = csrf
    return c


def test_requires_login():
    from app.main import app
    r = TestClient(app).get("/", follow_redirects=False)
    assert r.status_code == 303 and "/login" in r.headers["location"]


def test_pages_render(web, db, demo_client):
    assert "Centro di controllo" in web.get("/").text
    page = web.get(f"/clients/{demo_client.id}?days=30").text
    assert "Cosa funziona per" in page and "DATI DIMOSTRATIVI" in page and "Contenuti pubblicati" in page
    assert web.get("/compare").status_code == 200
    m = db.scalar(select(Media))
    assert "Classificazione del contenuto" in web.get(f"/media/{m.id}").text
    assert web.get("/system").status_code == 200
    assert web.get("/healthz").json()["ok"]


def test_csrf_enforced(web, demo_client):
    r = web.post(f"/clients/{demo_client.id}/connect-link", data={"csrf": "wrong"})
    assert r.status_code == 403


def test_report_approval_workflow(web, db, demo_client):
    r = web.post(f"/clients/{demo_client.id}/reports/generate", data={"csrf": web.csrf, "kind": "monthly_client",
                                                                      "period": _prev_month().isoformat()}, follow_redirects=False)
    rid = int(r.headers["location"].rsplit("/", 1)[1])
    assert web.get(f"/reports/{rid}").status_code == 200
    web.post(f"/reports/{rid}/notes", data={"csrf": web.csrf, "narr__titolo_sintesi": "Sintesi rivista dal team", "agency_notes": "Nota"})
    web.post(f"/reports/{rid}/mark-sent", data={"csrf": web.csrf})
    db.expire_all()
    rep = db.get(Report, rid)
    assert rep.status == "draft" and rep.narrative["titolo_sintesi"] == "Sintesi rivista dal team"  # non inviabile da bozza
    web.post(f"/reports/{rid}/approve", data={"csrf": web.csrf})
    db.expire_all()
    rep = db.get(Report, rid)
    assert rep.status == "approved" and rep.approved_by == "team@alchimia.test" and rep.pdf_path
    assert web.get(f"/reports/{rid}/pdf").content[:4] == b"%PDF"
    web.post(f"/reports/{rid}/mark-sent", data={"csrf": web.csrf})
    db.expire_all()
    assert db.get(Report, rid).status == "sent"


def test_client_onboarding_oauth(web, db, sim, monkeypatch):
    r = web.post("/clients/new", data={"csrf": web.csrf, "name": "Ristorante Da Mario", "sector": "ristorazione",
                                       "content_pillars": "Piatti\nStaff"}, follow_redirects=False)
    cid = int(r.headers["location"].rsplit("/", 1)[1])
    web.post(f"/clients/{cid}/connect-link", data={"csrf": web.csrf})
    page = web.get(f"/clients/{cid}").text
    token = re.search(r"/connect/([A-Za-z0-9_\-]+)", page).group(1)
    public = TestClient(web.app)  # il cliente non è loggato
    assert "Collega il tuo account Instagram" in public.get(f"/connect/{token}").text
    start = public.get(f"/connect/{token}/start", follow_redirects=False)
    assert start.headers["location"].startswith("https://www.instagram.com/oauth/authorize")
    state = re.search(r"state=([^&]+)", start.headers["location"]).group(1)
    # la callback usa il simulatore al posto di Meta
    import app.main as main_mod
    monkeypatch.setattr(main_mod, "_meta_transport", lambda: sim.transport())
    monkeypatch.setattr(main_mod, "_first_sync", lambda acc_id: None)
    # account già collegato al cliente demo -> deve essere rifiutato (no mescolanza di dati tra clienti)
    cb = public.get(f"/oauth/instagram/callback?code=ABC&state={state}")
    assert cb.status_code == 400 and "già collegato" in cb.text
    db.execute(IgAccount.__table__.delete())
    db.commit()
    start = public.get(f"/connect/{token}/start", follow_redirects=False)
    state = re.search(r"state=([^&]+)", start.headers["location"]).group(1)
    cb = public.get(f"/oauth/instagram/callback?code=ABC&state={state}")
    assert cb.status_code == 200 and "collegato correttamente" in cb.text
    replay = public.get(f"/oauth/instagram/callback?code=ABC&state={state}")
    assert replay.status_code == 400  # state monouso
    db.expire_all()
    acc = db.scalar(select(IgAccount).where(IgAccount.client_id == cid))
    assert acc and acc.username == sim.username and "SIMLONG" not in acc.token_encrypted


def _signed(payload: dict, secret="app-secret-test"):
    p = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    sig = base64.urlsafe_b64encode(hmac.new(secret.encode(), p.encode(), hashlib.sha256).digest()).decode().rstrip("=")
    return f"{sig}.{p}"


def test_meta_data_deletion_callback(web, db, demo_client, sim):
    assert web.post("/meta/data-deletion", data={"signed_request": _signed({"user_id": sim.ig_user_id}, "wrong")}).status_code == 400
    r = web.post("/meta/data-deletion", data={"signed_request": _signed({"user_id": sim.ig_user_id})})
    assert r.status_code == 200 and "confirmation_code" in r.json()
    db.expire_all()
    assert db.scalar(select(IgAccount)) is None and db.scalar(select(Media)) is None


# ------------------------------------------------------------------ Business Manager
def test_business_manager_discovery_creates_clients(db, sim):
    from app.models import BusinessConnection, Client
    from app.services import business as bm
    from app.services.sync import sync_account
    conn = bm.save_connection(db, "SYSU_token", "BM Alchimia", transport=sim.transport(), is_demo=True)
    assert conn.status == "connected" and conn.system_user_name == "Alchimia Report Bot"
    res = bm.sync_connection(db, conn, transport=sim.transport())
    assert res["found"] == 1 and res["created"] == [sim.username] and res["pages_without_instagram"] == 1
    acc = db.scalar(select(IgAccount))
    assert acc.api_kind == "facebook_login" and acc.token_expires_at is None and acc.client.name == "Demo Skin Lab"
    # sync completo via graph.facebook.com con il token del System User
    r = sync_account(db, acc, transport=sim.transport())
    assert r.status == "ok" and acc.followers_count and db.scalar(select(Media))
    assert any("graph.facebook.com" in c for c in sim.calls)
    # seconda lettura: nessun duplicato
    res2 = bm.sync_connection(db, conn, transport=sim.transport())
    assert res2["created"] == [] and db.query(Client).count() == 1
    # account rimosso dal Business Manager -> segnalato, dati conservati
    conn.token_encrypted = __import__("app.security", fromlist=["encrypt"]).encrypt("SYSU_EMPTY")
    res3 = bm.sync_connection(db, conn, transport=sim.transport())
    assert res3["removed"] == [sim.username] and acc.status == "needs_reauth" and db.scalar(select(Media))


def test_business_manager_missing_permission(db, sim):
    from app.services import business as bm
    conn = bm.save_connection(db, "SYSU_NOINSIGHTS", transport=sim.transport())
    assert conn.status == "error" and "instagram_manage_insights" in conn.status_message


def test_business_page_and_connect(web, db, sim, monkeypatch):
    import app.main as main_mod
    db.query(IgAccount).delete()
    u = db.scalar(select(User))
    u.is_admin = True
    db.commit()
    monkeypatch.setattr(main_mod, "_meta_transport", lambda: sim.transport())
    monkeypatch.setattr(main_mod, "_sync_connection_accounts", lambda cid: None)
    assert "Come ottenere il token" in web.get("/business").text
    web.post("/business/connect", data={"csrf": web.csrf, "token": "SYSU_real", "name": "BM"})
    page = web.get("/business").text
    assert "@" + sim.username in page and "Pagina senza Instagram" in page and "SYSU_real" not in page


def test_daily_job_runs_business_discovery(db, sim):
    from app.services import business as bm
    conn = bm.save_connection(db, "SYSU_token", "BM", transport=sim.transport(), is_demo=True)
    db.commit()
    res = jobs.run_daily(db)
    assert res["business"]["BM"]["created"] == [sim.username] and res["sync"]["ok"] == 1


def test_yesterday_posts_in_digest_and_dashboard(web, db, demo_client):
    from datetime import datetime, timedelta, timezone
    from app.models import Media
    yday = reports.local_yesterday()
    m = db.scalar(select(Media).order_by(Media.timestamp.desc()))
    m.timestamp = datetime(yday.year, yday.month, yday.day, 11, 0)  # 12:00 italiane circa
    db.commit()
    rep = reports.build_daily_digest(db, yday)
    cf = rep.data["clients"][0]
    assert [p["media_id"] for p in cf["posts_yesterday"]] == [m.id]
    assert "Contenuti pubblicati ieri" in render_report(rep)
    assert "Come sono andati i contenuti di ieri" in web.get("/").text


def test_clients_tab(web, demo_client):
    page = web.get("/clients").text
    assert "I tuoi clienti" in page and f"/clients/{demo_client.id}" in page
    assert "Cliente Test" in web.get("/clients?q=cliente").text
    assert "Nessun cliente" in web.get("/clients?q=zzz").text
    assert "Cambia cliente" in web.get(f"/clients/{demo_client.id}").text


def test_campaigns_slide_editable(web, db, demo_client):
    r = web.post(f"/clients/{demo_client.id}/reports/generate", data={"csrf": web.csrf, "kind": "monthly_client",
                 "period": _prev_month().isoformat(), "include_campaigns": "on"}, follow_redirects=False)
    rid = int(r.headers["location"].rsplit("/", 1)[1])
    html = web.get(f"/reports/{rid}/html").text
    assert "Campagne pubblicitarie" in html and "da completare" in html
    web.post(f"/reports/{rid}/notes", data={"csrf": web.csrf, "narr__campagne_investimento": "1.250 € · 2 campagne",
                                            "narr__campagne_risultati": "84 contatti · 14,9 € a contatto"})
    html = web.get(f"/reports/{rid}/html").text
    assert "1.250 €" in html and "14,9 € a contatto" in html
