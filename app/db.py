from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    pass


_engine = None
_SessionLocal: sessionmaker | None = None


def get_engine():
    global _engine, _SessionLocal
    if _engine is None:
        url = get_settings().database_url
        # Railway/Render/Heroku forniscono "postgres://" o "postgresql://": usiamo il driver psycopg 3
        if url.startswith("postgres://"):
            url = "postgresql+psycopg://" + url[len("postgres://"):]
        elif url.startswith("postgresql://"):
            url = "postgresql+psycopg://" + url[len("postgresql://"):]
        kwargs = {"pool_pre_ping": True}
        if url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False}
        _engine = create_engine(url, **kwargs)
        if url.startswith("sqlite"):
            @event.listens_for(_engine, "connect")
            def _fk(dbapi_conn, _):  # pragma: no cover - sqlite only
                cur = dbapi_conn.cursor()
                cur.execute("PRAGMA foreign_keys=ON")
                cur.execute("PRAGMA journal_mode=WAL")
                cur.close()
        _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


def reset_engine():
    """Usato nei test per ricreare l'engine con una nuova DATABASE_URL."""
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _SessionLocal = None


def init_db():
    from app import models  # noqa: F401  registra i modelli

    Base.metadata.create_all(get_engine())
    _add_missing_columns()
    _bootstrap_admin()


def _add_missing_columns():
    """Migrazione leggera: aggiunge alle tabelle esistenti le colonne nuove del modello (mai rimuove o modifica dati)."""
    from sqlalchemy import inspect, text

    eng = get_engine()
    insp = inspect(eng)
    with eng.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            existing = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in existing:
                    continue
                coltype = col.type.compile(dialect=eng.dialect)
                default = ""
                if col.default is not None and getattr(col.default, "is_scalar", False):
                    v = col.default.arg
                    if isinstance(v, bool):
                        default = f" DEFAULT {'TRUE' if v else 'FALSE'}" if eng.dialect.name != "sqlite" else f" DEFAULT {int(v)}"
                    elif isinstance(v, (int, float)):
                        default = f" DEFAULT {v}"
                    elif isinstance(v, str):
                        default = " DEFAULT '" + v.replace("'", "''") + "'"
                conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN {col.name} {coltype}{default}'))


def _bootstrap_admin():
    """L'utente ADMIN_EMAIL esiste sempre ed ha la password ADMIN_PASSWORD (modificabili dalle variabili d'ambiente)."""
    s = get_settings()
    if not (s.admin_email and s.admin_password):
        return
    from sqlalchemy import select

    from app.models import User
    from app.security import hash_password, verify_password
    email = s.admin_email.strip().lower()
    with session_scope() as db:
        u = db.scalar(select(User).where(User.email == email))
        if u is None:
            db.add(User(email=email, password_hash=hash_password(s.admin_password.strip()), is_admin=True))
        else:
            u.is_admin = True
            if not verify_password(s.admin_password.strip(), u.password_hash):
                u.password_hash = hash_password(s.admin_password.strip())


@contextmanager
def session_scope() -> Iterator[Session]:
    get_engine()
    assert _SessionLocal is not None
    s = _SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def get_session() -> Iterator[Session]:
    """Dependency FastAPI."""
    get_engine()
    assert _SessionLocal is not None
    s = _SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()
