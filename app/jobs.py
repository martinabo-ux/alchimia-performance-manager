"""Pipeline automatiche (chiamate dallo scheduler, dalla CLI o dalla UI)."""
from __future__ import annotations

import logging
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.meta.client import MetaAPIError, TokenInvalidError
from app.meta.oauth import refresh_long_lived
from app.models import Alert, Client, IgAccount, SyncRun, utcnow
from app.security import decrypt, encrypt, redact
from app.services import reports
from app.services.sync import _alert, meta_today, sync_account
from app.services.tagging import tag_client

log = logging.getLogger("alchimia.jobs")


def transport_for(acc: IgAccount):
    if acc.is_demo:
        from app.meta.simulator import GraphSimulator
        return GraphSimulator.shared().transport()
    return None


def _run(db: Session, job: str) -> SyncRun:
    r = SyncRun(job=job)
    db.add(r)
    db.flush()
    return r


def _finish(r: SyncRun, status: str, msg: str, **details):
    r.status, r.message, r.finished_at = status, redact(msg)[:2000], utcnow()
    r.details = details


# ---------------------------------------------------------------- token
def refresh_tokens(db: Session, force: bool = False) -> dict:
    run = _run(db, "token_refresh")
    s = get_settings()
    done, failed = 0, 0
    for acc in db.scalars(select(IgAccount).where(IgAccount.status.in_(["connected", "error"]),
                                                  IgAccount.api_kind == "instagram_login")).all():
        if not force and acc.token_expires_at and acc.token_expires_at - utcnow() > timedelta(days=s.token_refresh_days_before):
            continue
        if acc.token_refreshed_at and utcnow() - acc.token_refreshed_at < timedelta(hours=24):
            continue  # Meta: il token deve avere almeno 24h
        try:
            res = refresh_long_lived(decrypt(acc.token_encrypted), transport=transport_for(acc))
            acc.token_encrypted = encrypt(res.access_token)
            acc.token_expires_at = res.expires_at
            acc.token_refreshed_at = utcnow()
            done += 1
        except TokenInvalidError:
            acc.status = "needs_reauth"
            acc.status_message = "Token non rinnovabile: serve un nuovo collegamento del cliente."
            _alert(db, acc, "token", "critical", f"@{acc.username}: {acc.status_message}", f"token:{acc.id}")
            failed += 1
        except MetaAPIError as e:
            failed += 1
            log.warning("Refresh token %s fallito: %s", acc.id, e)
    # avviso preventivo token in scadenza non rinnovati
    for acc in db.scalars(select(IgAccount).where(IgAccount.status == "connected", IgAccount.api_kind == "instagram_login")).all():
        if acc.token_expires_at and acc.token_expires_at - utcnow() < timedelta(days=7):
            _alert(db, acc, "token", "warning", f"@{acc.username}: token in scadenza il {acc.token_expires_at:%d/%m}", f"tokenexp:{acc.id}")
    _finish(run, "ok" if not failed else "partial", f"{done} token rinnovati, {failed} errori")
    return {"refreshed": done, "failed": failed}


# ---------------------------------------------------------------- sync
def sync_all(db: Session, mode: str = "full") -> dict:
    out = {"ok": 0, "partial": 0, "error": 0}
    accounts = db.scalars(select(IgAccount).join(Client).where(Client.active.is_(True),
                                                                IgAccount.status.in_(["connected", "error"]))).all()
    for acc in accounts:
        try:
            r = sync_account(db, acc, transport=transport_for(acc), mode=mode)
            out[r.status if r.status in out else "error"] += 1
            db.commit()  # commit per account: un errore non annulla gli altri
        except Exception as e:  # noqa: BLE001
            db.rollback()
            log.exception("Sync %s fallita", acc.id)
            _alert(db, acc, "sync_error", "warning", f"@{acc.username}: errore imprevisto ({e.__class__.__name__})", f"crash:{acc.id}:{meta_today()}")
            out["error"] += 1
    return out


def _alerts_from_digest(db: Session, rep):
    for cf in rep.data.get("clients", []):
        for a in cf.get("anomalies", []):
            up = a["direction"] == "up"
            _alert_client(db, cf["client_id"], "spike" if up else "drop", "positive" if up else "warning",
                          f"{cf['client']} · @{a['account']}: {a['label']} {'+' if a['delta_pct'] >= 0 else ''}{a['delta_pct']:.0f}% rispetto alla norma ({a['day']})",
                          f"anom:{cf['client_id']}:{a['metric']}:{a['day']}")
        for o in cf.get("outperformers", [])[:2]:
            _alert_client(db, cf["client_id"], "outperformer", "positive",
                          f"{cf['client']}: {o['format_label']} del {o['date'][:10]} sopra la norma (indice {o['composite']})",
                          f"outp:{o['media_id']}")


def _alert_client(db, client_id, kind, sev, msg, dedupe):
    if db.scalar(select(Alert).where(Alert.dedupe_key == dedupe)):
        return
    db.add(Alert(client_id=client_id, kind=kind, severity=sev, message=msg, dedupe_key=dedupe))


def run_daily(db: Session, day: date | None = None) -> dict:
    """Ogni giorno: rinnovo token, aggiornamento dati, classificazione nuovi contenuti, analisi, riepilogo operativo."""
    run = _run(db, "daily")
    db.commit()
    tok = refresh_tokens(db)
    from app.services.business import sync_all_connections
    bm = sync_all_connections(db)  # nuovi clienti nel Business Manager -> collegati automaticamente
    db.commit()
    sync = sync_all(db, "full")
    tagged = 0
    for c in db.scalars(select(Client).where(Client.active.is_(True))).all():
        tagged += tag_client(db, c, limit=60)
    day = day or meta_today() - timedelta(days=1)
    rep = reports.build_daily_digest(db, day)
    _alerts_from_digest(db, rep)
    _finish(run, "ok" if not sync["error"] else "partial", f"business manager {bm}, sync {sync}, token {tok}, {tagged} contenuti classificati",
            report_id=rep.id)
    db.commit()
    return {"business": bm, "sync": sync, "tokens": tok, "tagged": tagged, "report_id": rep.id}


def run_recent(db: Session) -> dict:
    """Ogni 6 ore: snapshot dei contenuti recenti (curve di crescita) e storie (disponibili solo 24h)."""
    return sync_all(db, "recent")


def last_full_week(today: date) -> date:
    monday = today - timedelta(days=today.weekday())
    return monday - timedelta(days=7)


def run_weekly(db: Session, today: date | None = None) -> list[int]:
    run = _run(db, "weekly")
    today = today or meta_today()
    week_start = last_full_week(today)
    ids = []
    for c in db.scalars(select(Client).where(Client.active.is_(True))).all():
        if not c.accounts:
            continue
        tag_client(db, c, limit=40)
        ids.append(reports.build_weekly(db, c, week_start).id)
    _finish(run, "ok", f"{len(ids)} report settimanali generati", report_ids=ids)
    db.commit()
    return ids


def run_monthly(db: Session, today: date | None = None) -> list[int]:
    run = _run(db, "monthly")
    today = today or meta_today()
    prev_month = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    ids = []
    for c in db.scalars(select(Client).where(Client.active.is_(True))).all():
        if not c.accounts:
            continue
        ids.append(reports.build_monthly_client(db, c, prev_month).id)  # bozza: richiede approvazione
        ids.append(reports.build_monthly_internal(db, c, prev_month).id)
        ids.append(reports.build_ped(db, c, prev_month).id)
    _finish(run, "ok", f"{len(ids)} report mensili generati (report cliente in bozza)", report_ids=ids)
    db.commit()
    return ids
