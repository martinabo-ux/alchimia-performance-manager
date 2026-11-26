"""Collegamento al Business Manager dell'agenzia (Facebook Login, token di System User).

Funzionamento:
  1. nel Business Manager di Alchimia Studio si crea un System User, gli si assegnano le Pagine
     Facebook dei clienti (con l'account Instagram collegato) e si genera un token che non scade;
  2. il token viene inserito una sola volta nella pagina "Business Manager" del tool (cifrato);
  3. a ogni aggiornamento il tool legge /me/accounts: ogni Pagina con un account Instagram
     professionale collegato diventa un account monitorato. I nuovi clienti vengono creati
     automaticamente, quelli rimossi dal Business Manager vengono segnalati.
"""
from __future__ import annotations

import logging
import re

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.meta.client import InstagramClient, MetaAPIError, TokenInvalidError
from app.models import Alert, BusinessConnection, Client, IgAccount, utcnow
from app.security import decrypt, encrypt, redact

log = logging.getLogger("alchimia.business")

REQUIRED_PERMISSIONS = ["instagram_basic", "instagram_manage_insights", "pages_show_list", "pages_read_engagement"]
PAGE_FIELDS = ("id,name,instagram_business_account{id,username,name,profile_picture_url,followers_count,media_count}")


class BusinessError(RuntimeError):
    pass


def _api(token: str, transport) -> InstagramClient:
    return InstagramClient(token, transport=transport, kind="facebook_login")


def inspect_token(token: str, transport: httpx.BaseTransport | None = None) -> dict:
    """Verifica il token: identità del System User e permessi concessi."""
    with _api(token, transport) as api:
        me = api.get("me", {"fields": "id,name"})
        try:
            perms = [p["permission"] for p in api.get("me/permissions").get("data", []) if p.get("status") == "granted"]
        except MetaAPIError:
            perms = []  # alcuni token non espongono /me/permissions: la verifica reale avviene sulla discovery
    missing = [p for p in REQUIRED_PERMISSIONS if perms and p not in perms]
    return {"id": str(me.get("id", "")), "name": me.get("name", ""), "permissions": perms, "missing": missing}


def discover(token: str, transport: httpx.BaseTransport | None = None) -> dict:
    """Elenca le Pagine visibili al System User e gli account Instagram professionali collegati."""
    found, pages_without_ig = [], []
    with _api(token, transport) as api:
        for page in api.paginate("me/accounts", {"fields": PAGE_FIELDS, "limit": 100}):
            ig = page.get("instagram_business_account")
            if ig and ig.get("id"):
                found.append({"ig_user_id": str(ig["id"]), "username": ig.get("username", ""), "name": ig.get("name", ""),
                              "followers_count": ig.get("followers_count"), "profile_picture_url": ig.get("profile_picture_url", ""),
                              "page_id": str(page.get("id", "")), "page_name": page.get("name", "")})
            else:
                pages_without_ig.append({"page_id": str(page.get("id", "")), "page_name": page.get("name", "")})
    return {"accounts": found, "pages_without_instagram": pages_without_ig}


def save_connection(db: Session, token: str, name: str = "", transport=None, is_demo: bool = False) -> BusinessConnection:
    info = inspect_token(token, transport)
    conn = db.scalar(select(BusinessConnection).where(BusinessConnection.system_user_id == info["id"])) if info["id"] else None
    if conn is None:
        conn = BusinessConnection(token_encrypted="")
        db.add(conn)
    conn.name = name or conn.name or "Business Manager"
    conn.system_user_id, conn.system_user_name = info["id"], info["name"]
    conn.token_encrypted = encrypt(token)
    conn.permissions = ",".join(info["permissions"])
    conn.is_demo = is_demo
    if info["missing"]:
        conn.status = "error"
        conn.status_message = "Permessi mancanti nel token: " + ", ".join(info["missing"])
    else:
        conn.status, conn.status_message = "connected", ""
    db.flush()
    # il token aggiornato vale anche per gli account già collegati tramite questo Business Manager
    for acc in conn.accounts:
        acc.token_encrypted = conn.token_encrypted
        if acc.status == "needs_reauth":
            acc.status, acc.status_message = "connected", ""
    return conn


def _slug(db: Session, name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:90] or "cliente"
    slug, n = base, 1
    while db.scalar(select(Client).where(Client.slug == slug)):
        n += 1
        slug = f"{base}-{n}"
    return slug


def sync_connection(db: Session, conn: BusinessConnection, transport=None, auto_create: bool | None = None) -> dict:
    """Allinea gli account monitorati con quanto visibile nel Business Manager."""
    auto_create = get_settings().business_auto_create_clients if auto_create is None else auto_create
    try:
        res = discover(decrypt(conn.token_encrypted), transport)
    except TokenInvalidError as e:
        conn.status, conn.status_message = "error", "Token non valido o revocato: generarne uno nuovo nel Business Manager."
        _alert(db, f"Business Manager «{conn.name}»: {conn.status_message}", f"bm-token:{conn.id}", "critical")
        log.warning("Discovery BM fallita: %s", e)
        return {"error": conn.status_message}
    except MetaAPIError as e:
        conn.status, conn.status_message = "error", redact(str(e))[:500]
        return {"error": conn.status_message}

    conn.status, conn.status_message = "connected", ""
    seen_ids = set()
    created, linked, updated = [], [], []
    for item in res["accounts"]:
        seen_ids.add(item["ig_user_id"])
        acc = db.scalar(select(IgAccount).where(IgAccount.ig_user_id == item["ig_user_id"]))
        if acc is None:
            if not auto_create:
                continue
            client = Client(name=item["page_name"] or item["name"] or item["username"], slug=_slug(db, item["page_name"] or item["username"]),
                            notes="Creato automaticamente dal Business Manager: completare il profilo strategico.")
            db.add(client)
            db.flush()
            acc = IgAccount(client_id=client.id, ig_user_id=item["ig_user_id"], token_encrypted=conn.token_encrypted)
            db.add(acc)
            created.append(item["username"])
            _alert(db, f"Nuovo cliente trovato nel Business Manager: @{item['username']} ({client.name}). Completa il profilo strategico.",
                   f"bm-new:{item['ig_user_id']}", "info", client_id=client.id)
        elif acc.api_kind != "facebook_login" or acc.connection_id != conn.id:
            linked.append(item["username"])  # account già collegato via link cliente: passa al token del BM
        else:
            updated.append(item["username"])
        acc.api_kind = "facebook_login"
        acc.connection_id = conn.id
        acc.token_encrypted = conn.token_encrypted
        acc.token_expires_at = None  # i token dei System User non scadono
        acc.username = item["username"] or acc.username
        acc.name = item["name"] or acc.name
        acc.page_id, acc.page_name = item["page_id"], item["page_name"]
        acc.followers_count = item["followers_count"] if item["followers_count"] is not None else acc.followers_count
        acc.profile_picture_url = item["profile_picture_url"] or acc.profile_picture_url
        acc.is_demo = conn.is_demo
        if acc.status in ("needs_reauth", "error") and acc.status_message.startswith(("Token", "Accesso")):
            acc.status, acc.status_message = "connected", ""
    removed = []
    for acc in db.scalars(select(IgAccount).where(IgAccount.connection_id == conn.id)).all():
        if acc.ig_user_id not in seen_ids and acc.status != "paused":
            acc.status = "needs_reauth"
            acc.status_message = "Accesso rimosso: l'account non è più assegnato al System User nel Business Manager."
            removed.append(acc.username)
            _alert(db, f"@{acc.username}: {acc.status_message}", f"bm-removed:{acc.id}", "warning", client_id=acc.client_id)
    conn.last_discovery_at = utcnow()
    conn.last_discovery = {"accounts": res["accounts"], "pages_without_instagram": res["pages_without_instagram"],
                           "created": created, "linked": linked, "removed": removed}
    db.flush()
    return {"found": len(res["accounts"]), "created": created, "linked": linked, "updated": updated, "removed": removed,
            "pages_without_instagram": len(res["pages_without_instagram"])}


def sync_all_connections(db: Session) -> dict:
    out = {}
    for conn in db.scalars(select(BusinessConnection)).all():
        transport = None
        if conn.is_demo:
            from app.meta.simulator import GraphSimulator
            transport = GraphSimulator.shared().transport()
        out[conn.name] = sync_connection(db, conn, transport)
    return out


def _alert(db, msg, dedupe, severity, client_id=None):
    if db.scalar(select(Alert).where(Alert.dedupe_key == dedupe, Alert.resolved.is_(False))):
        return
    db.add(Alert(client_id=client_id, kind="business", severity=severity, message=msg, dedupe_key=dedupe))
