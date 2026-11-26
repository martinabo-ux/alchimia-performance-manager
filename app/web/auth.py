from __future__ import annotations

import hmac

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.db import get_session
from app.models import User
from app.security import random_token


class LoginRequired(Exception):
    pass


def current_user(request: Request, db: Session = Depends(get_session)) -> User:
    uid = request.session.get("uid")
    user = db.get(User, uid) if uid else None
    if user is None:
        raise LoginRequired()
    return user


def csrf_token(request: Request) -> str:
    tok = request.session.get("csrf")
    if not tok:
        tok = random_token(16)
        request.session["csrf"] = tok
    return tok


async def verify_csrf(request: Request):
    if request.method in ("POST", "PUT", "DELETE"):
        form = await request.form()
        sent = form.get("csrf") or request.headers.get("x-csrf-token", "")
        if not sent or not hmac.compare_digest(str(sent), request.session.get("csrf", "")):
            raise HTTPException(status_code=403, detail="Token CSRF non valido: ricarica la pagina.")
