"""Flusso OAuth "Instagram API with Instagram Login" (Business Login for Instagram).

1. il cliente apre il link di collegamento generato dall'agenzia;
2. viene reindirizzato a www.instagram.com/oauth/authorize con gli scope minimi necessari;
3. Instagram richiama /oauth/instagram/callback con ?code=...&state=...;
4. il code viene scambiato con un token short-lived (1h) e poi con un long-lived (60 giorni);
5. il token long-lived viene rinnovato automaticamente (refresh_access_token) prima della scadenza.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx

from app.config import get_settings
from app.meta.client import MetaAPIError, _classify


@dataclass
class TokenResult:
    access_token: str
    expires_at: datetime | None
    user_id: str | None = None
    permissions: str = ""


def authorize_url(state: str) -> str:
    s = get_settings()
    q = {
        "client_id": s.meta_app_id,
        "redirect_uri": s.oauth_redirect_uri,
        "response_type": "code",
        "scope": s.meta_scopes,
        "state": state,
        "enable_fb_login": "0",
        "force_authentication": "1",  # evita di collegare per errore l'account già loggato nel browser
    }
    return f"{s.meta_oauth_authorize_url}?{urlencode(q)}"


def _http(transport: httpx.BaseTransport | None) -> httpx.Client:
    return httpx.Client(transport=transport, timeout=30.0)


def _check(resp: httpx.Response) -> dict:
    try:
        data = resp.json()
    except ValueError:
        data = {}
    if resp.status_code != 200 or "error" in data or "error_type" in data:
        if "error_type" in data:  # formato errori di api.instagram.com
            raise MetaAPIError(data.get("error_message", "Errore OAuth"), code=data.get("code"), status=resp.status_code)
        raise _classify(resp.status_code, data)
    return data


def _expires(expires_in: int | None) -> datetime | None:
    if not expires_in:
        return None
    return (datetime.now(timezone.utc) + timedelta(seconds=int(expires_in))).replace(tzinfo=None)


def exchange_code(code: str, transport: httpx.BaseTransport | None = None) -> TokenResult:
    """code -> token short-lived (valido ~1 ora)."""
    s = get_settings()
    code = code.split("#_")[0]  # Instagram aggiunge '#_' in coda al code
    with _http(transport) as h:
        resp = h.post(s.meta_oauth_token_url, data={
            "client_id": s.meta_app_id,
            "client_secret": s.meta_app_secret,
            "grant_type": "authorization_code",
            "redirect_uri": s.oauth_redirect_uri,
            "code": code,
        })
    data = _check(resp)
    if isinstance(data.get("data"), list) and data["data"]:  # alcune versioni incapsulano in data[]
        data = data["data"][0]
    perms = data.get("permissions", "")
    if isinstance(perms, list):
        perms = ",".join(perms)
    return TokenResult(access_token=data["access_token"], expires_at=_expires(3600),
                       user_id=str(data.get("user_id", "")) or None, permissions=perms)


def exchange_long_lived(short_token: str, transport: httpx.BaseTransport | None = None) -> TokenResult:
    """token short-lived -> long-lived (60 giorni)."""
    s = get_settings()
    with _http(transport) as h:
        resp = h.get(f"{s.meta_graph_host}/access_token", params={
            "grant_type": "ig_exchange_token",
            "client_secret": s.meta_app_secret,
            "access_token": short_token,
        })
    data = _check(resp)
    return TokenResult(access_token=data["access_token"], expires_at=_expires(data.get("expires_in")))


def refresh_long_lived(token: str, transport: httpx.BaseTransport | None = None) -> TokenResult:
    """Rinnovo: il token deve avere almeno 24h ed essere ancora valido; restituisce altri 60 giorni."""
    s = get_settings()
    with _http(transport) as h:
        resp = h.get(f"{s.meta_graph_host}/refresh_access_token", params={
            "grant_type": "ig_refresh_token",
            "access_token": token,
        })
    data = _check(resp)
    return TokenResult(access_token=data["access_token"], expires_at=_expires(data.get("expires_in")))
