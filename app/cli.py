"""Riga di comando: python -m app.cli <comando>

  gen-key                         genera una ENCRYPTION_KEY (Fernet) da mettere nel .env
  init-db                         crea le tabelle
  create-user EMAIL [--admin]     crea un utente del team (chiede la password)
  serve                           avvia la dashboard (uvicorn)
  worker                          avvia le automazioni pianificate (giornaliero/settimanale/mensile)
  sync [--client ID]              aggiorna subito i dati
  daily | weekly | monthly        esegue subito il job corrispondente
  verify --account USERNAME       FASE 4: verifica che i dati reali siano coerenti e aggiornati
  connect-token --client ID --token TOKEN   collega un account con un token già ottenuto (es. dal Graph Explorer)
  business-connect [--name N]     collega il Business Manager (chiede il token del System User) e importa i clienti
  business-sync                   rilegge gli account dal Business Manager
  demo                            crea un cliente DIMOSTRATIVO con dati simulati (solo per provare l'interfaccia)
"""
from __future__ import annotations

import argparse
import getpass
import logging
import sys
from datetime import timedelta

from sqlalchemy import select


def main(argv: list[str] | None = None):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="alchimia")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("gen-key")
    sub.add_parser("init-db")
    cu = sub.add_parser("create-user")
    cu.add_argument("email")
    cu.add_argument("--admin", action="store_true")
    cu.add_argument("--password", help="(solo per automazioni; altrimenti viene chiesta)")
    sv = sub.add_parser("serve")
    sv.add_argument("--host", default="0.0.0.0")
    sv.add_argument("--port", type=int, default=int(__import__("os").environ.get("PORT", 8000)))
    sub.add_parser("worker")
    sy = sub.add_parser("sync")
    sy.add_argument("--client", type=int)
    sub.add_parser("daily")
    sub.add_parser("weekly")
    sub.add_parser("monthly")
    ve = sub.add_parser("verify")
    ve.add_argument("--account", required=True)
    ct = sub.add_parser("connect-token")
    ct.add_argument("--client", type=int, required=True)
    ct.add_argument("--token", required=True)
    bc = sub.add_parser("business-connect")
    bc.add_argument("--name", default="")
    sub.add_parser("business-sync")
    sub.add_parser("demo")
    a = p.parse_args(argv)

    if a.cmd == "gen-key":
        from app.security import generate_fernet_key
        print(generate_fernet_key())
        return
    if a.cmd == "serve":
        import uvicorn
        uvicorn.run("app.main:app", host=a.host, port=a.port, proxy_headers=True, forwarded_allow_ips="*")
        return
    if a.cmd == "worker":
        from app.scheduler import main as worker_main
        worker_main()
        return

    from app.db import init_db, session_scope
    init_db()
    if a.cmd == "init-db":
        print("Database pronto.")
        return

    from app import jobs
    from app.models import Client, IgAccount, User

    with session_scope() as db:
        if a.cmd == "create-user":
            from app.security import hash_password
            pw = a.password or getpass.getpass("Password: ")
            if len(pw) < 10:
                sys.exit("La password deve avere almeno 10 caratteri.")
            u = db.scalar(select(User).where(User.email == a.email.lower()))
            if u:
                u.password_hash = hash_password(pw)
                print("Password aggiornata.")
            else:
                db.add(User(email=a.email.lower(), password_hash=hash_password(pw), is_admin=a.admin))
                print("Utente creato.")
        elif a.cmd == "sync":
            from app.services.sync import sync_account
            from app.services.tagging import tag_client
            q = select(IgAccount)
            if a.client:
                q = q.where(IgAccount.client_id == a.client)
            for acc in db.scalars(q).all():
                r = sync_account(db, acc, transport=jobs.transport_for(acc))
                print(f"@{acc.username}: {r.status} · {r.api_calls} chiamate · {r.message}")
                tag_client(db, acc.client)
        elif a.cmd == "daily":
            print(jobs.run_daily(db))
        elif a.cmd == "weekly":
            print(jobs.run_weekly(db))
        elif a.cmd == "monthly":
            print(jobs.run_monthly(db))
        elif a.cmd == "verify":
            verify(db, a.account)
        elif a.cmd == "connect-token":
            from app.meta.oauth import TokenResult
            from app.services.sync import connect_account
            c = db.get(Client, a.client) or sys.exit("Cliente non trovato")
            acc = connect_account(db, c, TokenResult(access_token=a.token, expires_at=None))
            print(f"Collegato @{acc.username} (id {acc.ig_user_id}) al cliente {c.name}. Esegui ora: python -m app.cli sync --client {c.id}")
        elif a.cmd == "business-connect":
            from app.services import business as bm
            token = getpass.getpass("Token del System User (non viene mostrato): ").strip()
            conn = bm.save_connection(db, token, a.name)
            print(f"System User: {conn.system_user_name} · stato {conn.status} {conn.status_message}")
            print(bm.sync_connection(db, conn))
            print("Ora esegui: python -m app.cli sync   (primo import dei dati)")
        elif a.cmd == "business-sync":
            from app.services import business as bm
            print(bm.sync_all_connections(db))
        elif a.cmd == "demo":
            seed_demo(db)


def seed_demo(db):
    from app.meta.oauth import TokenResult
    from app.meta.simulator import GraphSimulator
    from app.models import Client
    from app.services.sync import connect_account, sync_account
    from app.services.tagging import tag_client

    if db.scalar(select(Client).where(Client.slug == "demo-skin-lab")):
        print("Cliente demo già presente.")
        return
    c = Client(name="Demo Skin Lab (DATI SIMULATI)", slug="demo-skin-lab", sector="Cosmetica naturale",
               positioning="Skincare naturale formulata in laboratorio artigianale, prezzo medio-alto, approccio scientifico ma accessibile.",
               target_audience="Donne 25-45 attente agli ingredienti", tone_of_voice="Esperto e rassicurante, dà del tu, niente promesse miracolose",
               content_pillars=["Educazione skincare", "Ingredienti", "Dietro le quinte", "Prodotti", "Community"],
               goals="Vendite e-commerce e consulenze gratuite in DM", avoid="Claim medici, confronti diretti con marchi")
    db.add(c)
    db.flush()
    sim = GraphSimulator.shared()
    acc = connect_account(db, c, TokenResult(access_token="SIMLONG_demo", expires_at=None), transport=sim.transport(), is_demo=True)
    r = sync_account(db, acc, transport=sim.transport())
    n = tag_client(db, c)
    print(f"Demo creata: @{acc.username}, sync {r.status} ({r.api_calls} chiamate simulate), {n} contenuti classificati.")


def verify(db, username: str):
    """FASE 4: controlli di coerenza sui dati reali appena sincronizzati."""
    from app.models import AccountDailyMetric, IgAccount, Media, SyncRun, utcnow
    from app.services.analytics import m_interactions

    acc = db.scalar(select(IgAccount).where(IgAccount.username == username.lstrip("@")))
    if not acc:
        sys.exit("Account non trovato")
    ok, warn = [], []
    print(f"\n=== Verifica dati @{acc.username} (id {acc.ig_user_id}, {acc.account_type}) ===")
    if acc.is_demo:
        warn.append("Account DEMO (dati simulati): la verifica va fatta su un account reale.")
    ok.append(f"Profilo: {acc.followers_count} follower, {acc.media_count} contenuti, token valido fino a {acc.token_expires_at}")
    last = db.scalar(select(SyncRun).where(SyncRun.account_id == acc.id).order_by(SyncRun.started_at.desc()))
    if last:
        (ok if last.status == "ok" else warn).append(f"Ultima sincronizzazione {last.started_at:%d/%m %H:%M} UTC: {last.status} ({last.api_calls} chiamate) {last.message[:200]}")
    for scope, ms in (acc.metric_availability or {}).items():
        bad = [m for m, i in ms.items() if not i.get("ok")]
        good = [m for m, i in ms.items() if i.get("ok")]
        ok.append(f"{scope}: disponibili {', '.join(good) or '—'}")
        if bad:
            warn.append(f"{scope}: NON disponibili {', '.join(bad)} → {ms[bad[0]].get('reason', '')[:160]}")
    rows = db.scalars(select(AccountDailyMetric).where(AccountDailyMetric.account_id == acc.id)
                      .order_by(AccountDailyMetric.day.desc()).limit(10)).all()
    print("\nUltimi giorni (confronta con Instagram > Dashboard professionale > Insights):")
    print(f"{'giorno':<12}{'views':>9}{'reach':>9}{'interaz.':>9}{'nuovi f.':>9}{'follow':>8}{'unfoll.':>8}{'totale f.':>10}")
    for r in rows:
        print(f"{r.day.isoformat():<12}{r.views or '-':>9}{r.reach or '-':>9}{r.total_interactions or '-':>9}{r.new_followers or '-':>9}"
              f"{r.follows or '-':>8}{r.unfollows or '-':>8}{(str(r.followers_total) + ('*' if r.followers_estimated else '')) if r.followers_total else '-':>10}")
    # coerenza semantica follows_and_unfollows vs variazione reale (servono 2 snapshot reali consecutivi)
    real = [r for r in rows if r.followers_total is not None and not r.followers_estimated]
    for a_, b_ in zip(real, real[1:]):
        if a_.day - b_.day == timedelta(days=1) and a_.follows is not None and a_.unfollows is not None:
            diff = a_.followers_total - b_.followers_total
            net = a_.follows - a_.unfollows
            (ok if abs(diff - net) <= max(3, abs(diff) * 0.3) else warn).append(
                f"{a_.day}: variazione follower reale {diff:+d} vs follows-unfollows {net:+d} (verifica semantica FOLLOWER/NON_FOLLOWER)")
    media = db.scalars(select(Media).where(Media.account_id == acc.id).order_by(Media.timestamp.desc()).limit(5)).all()
    print("\nUltimi contenuti (confronta con 'Visualizza insights' del post in app):")
    for m in media:
        print(f"  {m.timestamp:%d/%m %H:%M} {m.format:<9} views={m.views} reach={m.reach} like={m.likes or m.like_count} "
              f"comm={m.comments or m.comments_count} salv={m.saved} cond={m.shares} interaz={m_interactions(m)} {m.permalink}")
        if m.insights_error:
            warn.append(f"Insights {m.permalink}: {m.insights_error[:160]}")
        if m.insights_updated_at and utcnow() - m.insights_updated_at > timedelta(days=2) and utcnow() - m.timestamp < timedelta(days=30):
            warn.append(f"Insights non aggiornati da più di 2 giorni: {m.permalink}")
    print("\nOK:")
    for x in ok:
        print("  ✔", x)
    print("\nDA VERIFICARE:" if warn else "\nNessuna anomalia rilevata.")
    for x in warn:
        print("  ⚠", x)
    print("\n(*) totale follower ricostruito a ritroso da follows/unfollows per lo storico precedente al collegamento.")


if __name__ == "__main__":
    main()
