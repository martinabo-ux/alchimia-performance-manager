"""Cifratura dei token, hashing password, redazione dei segreti nei log."""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets

from cryptography.fernet import Fernet, InvalidToken

from app.config import get_settings


class CryptoError(RuntimeError):
    pass


def _fernet() -> Fernet:
    s = get_settings()
    key = s.encryption_key
    if not key:
        if s.env == "production":
            raise CryptoError("ENCRYPTION_KEY mancante: impossibile cifrare i token in produzione.")
        # sviluppo/test: chiave derivata dalla SECRET_KEY (mai usare in produzione)
        key = base64.urlsafe_b64encode(hashlib.sha256(("dev:" + s.secret_key).encode()).digest()).decode()
    return Fernet(key.encode() if isinstance(key, str) else key)


def encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt(value: str) -> str:
    try:
        return _fernet().decrypt(value.encode()).decode()
    except InvalidToken as e:  # chiave cambiata o dato corrotto
        raise CryptoError("Impossibile decifrare il token: ENCRYPTION_KEY errata?") from e


def generate_fernet_key() -> str:
    return Fernet.generate_key().decode()


# --- password (scrypt, libreria standard) ---
def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt_b64, dk_b64 = stored.split("$")
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(dk_b64)
    except ValueError:
        return False
    dk = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return hmac.compare_digest(dk, expected)


def random_token(nbytes: int = 24) -> str:
    return secrets.token_urlsafe(nbytes)


_SECRET_RE = re.compile(r"(access_token|client_secret|code)=([^&\s\"']+)")


def redact(text: str) -> str:
    """Rimuove token e segreti da URL/messaggi prima di salvarli nei log."""
    return _SECRET_RE.sub(lambda m: f"{m.group(1)}=***", text or "")
