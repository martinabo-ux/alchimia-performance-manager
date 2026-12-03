import httpx
import pytest

from app.meta import oauth
from app.meta.client import (
    InstagramClient,
    MetricUnsupportedError,
    RateLimitError,
    TokenInvalidError,
    parse_insights,
)
from app.security import decrypt, encrypt, hash_password, redact, verify_password


def test_encryption_roundtrip_and_password():
    tok = "IGAAsecret-token"
    enc = encrypt(tok)
    assert tok not in enc and decrypt(enc) == tok
    h = hash_password("una-password-lunga")
    assert verify_password("una-password-lunga", h) and not verify_password("sbagliata", h)
    assert "abc" not in redact("https://x?access_token=abc&client_secret=def")


def test_parse_insights_formats():
    payload = {"data": [
        {"name": "reach", "period": "day", "total_value": {"value": 120}},
        {"name": "follows_and_unfollows", "total_value": {"value": 15, "breakdowns": [{"dimension_keys": ["follow_type"], "results": [
            {"dimension_values": ["FOLLOWER"], "value": 12}, {"dimension_values": ["NON_FOLLOWER"], "value": 3}]}]}},
        {"name": "saved", "period": "lifetime", "values": [{"value": 9}]},
        {"name": "follower_count", "period": "day", "values": [{"value": 4, "end_time": "2026-11-20T08:00:00+0000"},
                                                             {"value": 6, "end_time": "2026-11-21T08:00:00+0000"}]},
    ]}
    out = parse_insights(payload)
    assert out["reach"] == 120
    assert out["follows_and_unfollows"]["breakdown"] == {"FOLLOWER": 12, "NON_FOLLOWER": 3}
    assert out["saved"] == 9
    assert out["follower_count"][1] == ("2026-11-21T08:00:00+0000", 6)


def _transport(handler):
    return httpx.MockTransport(handler)


def test_probe_isolates_unsupported_metric():
    def handler(req):
        metrics = req.url.params["metric"].split(",")
        if "profile_views" in metrics:
            return httpx.Response(400, json={"error": {"message": "(#100) The value must be a valid insights metric", "code": 100}})
        return httpx.Response(200, json={"data": [{"name": m, "total_value": {"value": 1}} for m in metrics]})

    with InstagramClient("tok", transport=_transport(handler), sleep=lambda s: None) as api:
        vals, unsup = api.insights_with_probe("1", ["reach", "views", "profile_views"], {"period": "day"})
    assert vals == {"reach": 1, "views": 1}
    assert list(unsup) == ["profile_views"]


def test_retry_on_rate_limit_then_success():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(400, json={"error": {"message": "Application request limit reached", "code": 4}})
        return httpx.Response(200, json={"id": "1"})

    slept = []
    with InstagramClient("tok", transport=_transport(handler), sleep=slept.append) as api:
        assert api.get("me") == {"id": "1"}
    assert calls["n"] == 3 and len(slept) == 2


def test_rate_limit_gives_up_and_token_error_is_typed():
    def rl(req):
        return httpx.Response(400, json={"error": {"message": "limit", "code": 17}})
    with InstagramClient("tok", transport=_transport(rl), sleep=lambda s: None, max_retries=1) as api:
        with pytest.raises(RateLimitError):
            api.get("me")

    def expired(req):
        return httpx.Response(400, json={"error": {"message": "Session has expired", "code": 190, "error_subcode": 463}})
    with InstagramClient("tok", transport=_transport(expired), sleep=lambda s: None) as api:
        with pytest.raises(TokenInvalidError):
            api.get("me")


def test_access_token_never_in_error_message():
    def handler(req):
        return httpx.Response(400, json={"error": {"message": "bad https://graph.instagram.com/x?access_token=SECRET123", "code": 100}})
    with InstagramClient("SECRET123", transport=_transport(handler), sleep=lambda s: None) as api:
        with pytest.raises(Exception) as e:
            api.get("x/insights", {"metric": "reach"})
    assert "SECRET123" not in str(e.value)


def test_oauth_flow_with_simulator(sim):
    url = oauth.authorize_url("STATE123")
    assert "instagram_business_manage_insights" in url and "state=STATE123" in url and "client_id=123456" in url
    short = oauth.exchange_code("CODE42#_", transport=sim.transport())
    assert short.access_token == "SIMSHORT_CODE42" and short.user_id == sim.ig_user_id
    assert "instagram_business_manage_insights" in short.permissions
    long = oauth.exchange_long_lived(short.access_token, transport=sim.transport())
    assert long.access_token.startswith("SIMLONG_") and long.expires_at is not None
    ref = oauth.refresh_long_lived(long.access_token, transport=sim.transport())
    assert ref.access_token != long.access_token


def test_oauth_bad_code(sim):
    from app.meta.client import MetaAPIError
    with pytest.raises(MetaAPIError):
        oauth.exchange_code("BADCODE", transport=sim.transport())


def test_pagination_follows_next_without_duplicates(sim):
    with InstagramClient("SIMLONG_x", transport=sim.transport()) as api:
        items = list(api.media_list(sim.ig_user_id, "id,caption", max_items=500))
    ids = [i["id"] for i in items]
    assert len(ids) == len(set(ids)) == len(sim.media)


def test_postgres_url_normalized_and_admin_bootstrap(monkeypatch):
    from sqlalchemy import select

    from app.config import get_settings
    from app.db import init_db, session_scope
    from app.models import User
    monkeypatch.setattr(get_settings(), "admin_email", "Admin@Alchimia.test")
    monkeypatch.setattr(get_settings(), "admin_password", "password-lunga-123")
    init_db()
    init_db()  # idempotente
    with session_scope() as db:
        users = db.scalars(select(User)).all()
        assert len(users) == 1 and users[0].email == "admin@alchimia.test" and users[0].is_admin


def test_admin_password_follows_env(monkeypatch):
    from sqlalchemy import select

    from app.config import get_settings
    from app.db import init_db, session_scope
    from app.models import User
    from app.security import verify_password
    monkeypatch.setattr(get_settings(), "admin_email", "a@b.it")
    monkeypatch.setattr(get_settings(), "admin_password", "prima-password-1")
    init_db()
    monkeypatch.setattr(get_settings(), "admin_password", "nuova-password-2")
    init_db()
    with session_scope() as db:
        u = db.scalar(select(User).where(User.email == "a@b.it"))
        assert verify_password("nuova-password-2", u.password_hash)


def test_http_client_logs_never_contain_tokens(caplog, sim):
    import logging
    caplog.set_level(logging.DEBUG)
    with InstagramClient("SECRET_TOKEN_XYZ", transport=sim.transport()) as api:
        api.get("me", {"fields": "id"})
    assert "SECRET_TOKEN_XYZ" not in caplog.text
