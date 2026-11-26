import os
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="alchimia-test-"))
os.environ.update({
    "DATABASE_URL": f"sqlite:///{_TMP / 'test.db'}",
    "DATA_DIR": str(_TMP / "data"),
    "ENV": "test",
    "SECRET_KEY": "test-secret",
    "META_APP_ID": "123456",
    "META_APP_SECRET": "app-secret-test",
    "ANTHROPIC_API_KEY": "",
    "BASE_URL": "http://testserver",
    "SMTP_HOST": "",
})

import pytest  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.db import Base, get_engine, init_db, reset_engine, session_scope  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_db():
    get_settings.cache_clear()
    reset_engine()
    init_db()
    yield
    Base.metadata.drop_all(get_engine())
    reset_engine()


@pytest.fixture
def sim():
    from app.meta.simulator import GraphSimulator
    s = GraphSimulator()
    GraphSimulator._shared = s
    return s


@pytest.fixture
def db():
    with session_scope() as s:
        yield s


@pytest.fixture
def demo_client(db, sim):
    """Cliente con account simulato già sincronizzato."""
    from app.meta.oauth import TokenResult
    from app.models import Client
    from app.services.sync import connect_account, sync_account
    from app.services.tagging import tag_client

    c = Client(name="Cliente Test", slug="cliente-test", sector="cosmetica", content_pillars=["Educazione", "Prodotti"])
    db.add(c)
    db.flush()
    acc = connect_account(db, c, TokenResult(access_token="SIMLONG_x", expires_at=None), transport=sim.transport(), is_demo=True)
    sync_account(db, acc, transport=sim.transport())
    tag_client(db, c)
    db.flush()
    return c
