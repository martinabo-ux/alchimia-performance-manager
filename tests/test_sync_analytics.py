from datetime import date, datetime, timedelta

from sqlalchemy import func, select

from app.models import AccountDailyMetric, Alert, Client, IgAccount, Media, MediaInsightSnapshot, MediaTags
from app.services import analytics as an
from app.services.sync import meta_today, sync_account


def test_full_sync_populates_history(db, demo_client, sim):
    acc = demo_client.accounts[0]
    assert acc.status == "connected" and acc.followers_count > 8000
    days = db.scalar(select(func.count(AccountDailyMetric.id)).where(AccountDailyMetric.account_id == acc.id))
    assert days >= 30
    row = db.scalar(select(AccountDailyMetric).where(AccountDailyMetric.account_id == acc.id,
                                                     AccountDailyMetric.day == meta_today() - timedelta(days=2)))
    assert row.views and row.reach and row.total_interactions is not None
    assert row.follows is not None and row.unfollows is not None
    assert row.profile_views is None  # non supportata nel simulatore -> resta None, mai 0
    avail = acc.metric_availability
    assert avail["account"]["profile_views"]["ok"] is False
    assert avail["media_REELS"]["profile_visits"]["ok"] is False  # come documentato: non disponibile sui Reel
    assert avail["media_FEED"]["profile_visits"]["ok"] is True
    media = db.scalars(select(Media).where(Media.account_id == acc.id)).all()
    assert len(media) == len(sim.media)
    reel = next(m for m in media if m.format == "REEL" and m.reach)
    assert reel.profile_visits is None and reel.avg_watch_time_ms
    carousel = next(m for m in media if m.format == "CAROUSEL")
    assert carousel.children_count == 6 and carousel.bio_link_clicks is not None
    assert any(m.thumbnail_path for m in media)
    # storico follower ricostruito e marcato come stimato
    est = db.scalar(select(func.count(AccountDailyMetric.id)).where(AccountDailyMetric.account_id == acc.id,
                                                                    AccountDailyMetric.followers_estimated.is_(True)))
    assert est >= 25


def test_resync_is_idempotent_and_adds_snapshots(db, demo_client, sim):
    acc = demo_client.accounts[0]
    n_media = db.scalar(select(func.count(Media.id)))
    n_snap = db.scalar(select(func.count(MediaInsightSnapshot.id)))
    r = sync_account(db, acc, transport=sim.transport(), mode="full")
    assert r.status == "ok"
    assert db.scalar(select(func.count(Media.id))) == n_media
    assert db.scalar(select(func.count(MediaInsightSnapshot.id))) > n_snap
    # il secondo sync richiede solo 3 giorni e salta le metriche note come non supportate
    assert r.api_calls < 120


def test_expired_token_marks_reauth_and_alerts(db, demo_client, sim):
    from app.security import encrypt
    acc = demo_client.accounts[0]
    acc.token_encrypted = encrypt("EXPIRED_token")
    r = sync_account(db, acc, transport=sim.transport())
    assert r.status == "error" and acc.status == "needs_reauth"
    assert db.scalar(select(Alert).where(Alert.kind == "token", Alert.severity == "critical"))


def _m(**kw):
    base = dict(account_id=1, ig_media_id=str(id(kw)), media_type="IMAGE", format="IMAGE", timestamp=datetime(2026, 11, 1))
    base.update(kw)
    return Media(**base)


def test_engagement_formulas():
    m = _m(reach=1000, likes=50, comments=10, saved=30, shares=10, followers_at_publish=5000, profile_visits=20, follows=5, bio_link_clicks=5)
    assert an.m_interactions(m) == 100
    assert an.er_reach(m) == 10.0
    assert an.er_followers(m) == 2.0
    assert an.interest_rate(m) == 4.0
    assert an.profile_visit_rate(m) == 2.0
    assert an.conversion_rate(m) == 1.0
    m2 = _m(reach=1000, total_interactions=80, likes=50)
    assert an.m_interactions(m2) == 80  # total_interactions di Meta ha la precedenza
    m3 = _m(reach=None)
    assert an.er_reach(m3) is None


def test_index_relative_to_own_baseline():
    peers = [_m(reach=r, likes=r // 20, format="REEL") for r in (900, 1000, 1100, 1000, 950)]
    base = an.build_baseline(peers)
    star = an.score_content(_m(reach=1500, likes=75, format="REEL"), base)
    assert round(star.index_format["visibilita"]) == 150
    assert "Visibilità" in star.strengths


def test_anomaly_detection(db, sim):
    c = Client(name="A", slug="a")
    db.add(c)
    db.flush()
    acc = IgAccount(client_id=c.id, ig_user_id="9", username="a", token_encrypted="x")
    db.add(acc)
    db.flush()
    d0 = date(2026, 11, 1)
    for i in range(28):
        db.add(AccountDailyMetric(account_id=acc.id, day=d0 + timedelta(days=i), reach=1000 + (i % 5) * 20, views=3000 + (i % 3) * 50))
    db.add(AccountDailyMetric(account_id=acc.id, day=d0 + timedelta(days=28), reach=400, views=3050))
    db.flush()
    an_ = an.detect_anomalies(db, c, d0 + timedelta(days=28))
    assert any(a["metric"] == "reach" and a["direction"] == "down" for a in an_)
    assert not any(a["metric"] == "views" for a in an_)


def test_learn_patterns_discovers_planted_effect(db, demo_client):
    # etichetta manualmente lo stile come farebbe il team/AI sui Reel educativi
    media = an.client_media(db, demo_client)
    for m in media:
        t = m.tags or MediaTags(media_id=m.id)
        t.communication_style = "persona che parla in camera" if (m.format == "REEL" and m.avg_watch_time_ms and m.avg_watch_time_ms > 9000) else "testo a schermo"
        t.source = "manual"
        if m.tags is None:
            db.add(t)
            m.tags = t
    db.flush()
    base = an.build_baseline(media)
    scores = [an.score_content(m, base) for m in media]
    pats = an.learn_patterns(scores)
    assert any(p.dimension == "format" and p.value == "Reel" and p.objective == "visibilita" and p.lift_pct > 0 for p in pats)
    assert any(p.dimension == "format" and p.value == "Carosello" and p.objective == "interesse" and p.lift_pct > 0 for p in pats)
    assert all(p.confidence in ("forte", "moderata", "indicativa") for p in pats)


def test_period_summary_uses_dedup_reach_when_available(db, demo_client, sim):
    from app.services.sync import fetch_period_totals
    acc = demo_client.accounts[0]
    end = meta_today() - timedelta(days=1)
    start = end - timedelta(days=6)
    no_dedup = an.period_summary(db, demo_client, start, end)
    assert no_dedup["reach_is_deduplicated"] is False
    tot = fetch_period_totals(db, acc, start, end, transport=sim.transport())
    with_dedup = an.period_summary(db, demo_client, start, end, {acc.id: tot})
    assert with_dedup["reach_is_deduplicated"] is True
    assert with_dedup["reach"] < no_dedup["reach"]  # la copertura deduplicata è inferiore alla somma dei giorni
    assert with_dedup["net_followers"] is not None


def test_profile_views_fallback_from_content(db, demo_client):
    end = meta_today() - timedelta(days=1)
    s = an.period_summary(db, demo_client, end - timedelta(days=29), end)
    # il simulatore rifiuta profile_views a livello account: si usano le visite generate dai contenuti
    assert s["profile_views"] and s["profile_views_source"] == "contenuti"
