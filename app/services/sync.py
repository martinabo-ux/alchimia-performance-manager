"""Sincronizzazione dati Instagram -> database."""
from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.meta import catalog
from app.meta.client import (
    InstagramClient,
    MetaAPIError,
    PermissionDeniedError,
    TokenInvalidError,
)
from app.meta.oauth import TokenResult
from app.models import (
    AccountDailyMetric,
    Alert,
    Client,
    IgAccount,
    Media,
    MediaInsightSnapshot,
    PeriodMetric,
    SyncRun,
    utcnow,
)
from app.security import decrypt, encrypt, redact

log = logging.getLogger("alchimia.sync")

REPROBE_AFTER_DAYS = 7


# ---------------------------------------------------------------- utilità tempo
def meta_tz() -> ZoneInfo:
    return ZoneInfo(get_settings().meta_insights_tz)


def meta_today() -> date:
    return datetime.now(meta_tz()).date()


def day_bounds(d: date) -> tuple[int, int]:
    tz = meta_tz()
    start = datetime.combine(d, time.min, tzinfo=tz)
    end = datetime.combine(d + timedelta(days=1), time.min, tzinfo=tz)
    return int(start.timestamp()), int(end.timestamp())


def parse_ig_time(s: str) -> datetime:
    # "2026-11-20T08:00:00+0000"
    dt = datetime.strptime(s, "%Y-%m-%dT%H:%M:%S%z")
    return dt


def to_naive_utc(dt: datetime) -> datetime:
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------- collegamento
def connect_account(db: Session, client: Client, token: TokenResult,
                    transport: httpx.BaseTransport | None = None, is_demo: bool = False) -> IgAccount:
    """Salva (o aggiorna) l'account collegato via OAuth per il cliente indicato."""
    with InstagramClient(token.access_token, transport=transport) as api:
        profile = api.me(catalog.PROFILE_FIELDS)
    ig_user_id = str(profile.get("user_id") or profile.get("id") or token.user_id)
    acc = db.scalar(select(IgAccount).where(IgAccount.ig_user_id == ig_user_id))
    if acc and acc.client_id != client.id:
        raise ValueError(
            f"L'account @{profile.get('username')} è già collegato al cliente '{acc.client.name}'. "
            "Scollegalo prima di associarlo a un altro cliente."
        )
    if acc is None:
        acc = IgAccount(client_id=client.id, ig_user_id=ig_user_id, token_encrypted="")
        db.add(acc)
    acc.username = profile.get("username", "")
    acc.name = profile.get("name", "")
    acc.account_type = profile.get("account_type", "")
    acc.profile_picture_url = profile.get("profile_picture_url", "")
    acc.followers_count = profile.get("followers_count")
    acc.follows_count = profile.get("follows_count")
    acc.media_count = profile.get("media_count")
    acc.token_encrypted = encrypt(token.access_token)
    acc.token_expires_at = token.expires_at
    acc.token_refreshed_at = utcnow()
    acc.granted_scopes = token.permissions or acc.granted_scopes
    acc.status = "connected"
    acc.status_message = ""
    acc.is_demo = is_demo
    db.flush()
    return acc


# ---------------------------------------------------------------- availability
def _avail(acc: IgAccount, scope: str) -> dict:
    data = dict(acc.metric_availability or {})
    return dict(data.get(scope, {}))


def _known_unsupported(acc: IgAccount, scope: str) -> set[str]:
    out = set()
    for m, info in _avail(acc, scope).items():
        if not info.get("ok"):
            checked = datetime.fromisoformat(info.get("checked_at", "2000-01-01T00:00:00"))
            if utcnow() - checked < timedelta(days=REPROBE_AFTER_DAYS):
                out.add(m)
    return out


def _record_avail(acc: IgAccount, scope: str, ok: list[str], unsupported: dict[str, str]):
    data = dict(acc.metric_availability or {})
    sc = dict(data.get(scope, {}))
    now = utcnow().isoformat(timespec="seconds")
    for m in ok:
        sc[m] = {"ok": True, "checked_at": now}
    for m, reason in unsupported.items():
        sc[m] = {"ok": False, "checked_at": now, "reason": redact(reason)[:300]}
    data[scope] = sc
    acc.metric_availability = data  # riassegnazione: SQLAlchemy rileva la modifica del JSON


# ---------------------------------------------------------------- sync principale
class SyncContext:
    def __init__(self, db: Session, acc: IgAccount, run: SyncRun, transport):
        self.db, self.acc, self.run, self.transport = db, acc, run, transport
        self.errors: list[str] = []


def sync_account(db: Session, acc: IgAccount, *, transport: httpx.BaseTransport | None = None,
                 mode: str = "full", now: datetime | None = None) -> SyncRun:
    """mode = full (giornaliero: profilo, metriche account, contenuti) | recent (contenuti < 72h e storie)."""
    run = SyncRun(account_id=acc.id, job=f"sync_{mode}")
    db.add(run)
    db.flush()
    if acc.status == "paused":
        run.status, run.message, run.finished_at = "ok", "Account in pausa: nessuna sincronizzazione", utcnow()
        return run
    try:
        token = decrypt(acc.token_encrypted)
    except Exception as e:  # noqa: BLE001
        return _fail(db, acc, run, f"Token non leggibile: {e}", critical=True)

    api = InstagramClient(token, transport=transport, kind=acc.api_kind)
    ctx = SyncContext(db, acc, run, transport)
    first_sync = acc.last_synced_at is None
    try:
        if mode == "full":
            _sync_profile(ctx, api)
            days = get_settings().backfill_days if first_sync else 3  # i dati Meta si consolidano fino a 48h
            _sync_account_days(ctx, api, days)
            _sync_follower_count(ctx, api)
            _backfill_followers(ctx)
            _sync_audience(ctx, api)
            _sync_media(ctx, api, max_items=get_settings().backfill_media if first_sync else 60)
            _sync_media_insights(ctx, api, now=now, only_recent=False)
        else:
            _sync_media(ctx, api, max_items=15)
            _sync_media_insights(ctx, api, now=now, only_recent=True)
        _sync_stories(ctx, api, now=now)
    except TokenInvalidError as e:
        acc.status = "needs_reauth"
        acc.status_message = ("Token del System User non valido o revocato: generarne uno nuovo nel Business Manager."
                              if acc.api_kind == "facebook_login" else
                              "Token scaduto o revocato: inviare al cliente un nuovo link di collegamento.")
        _alert(db, acc, "token", "critical", f"@{acc.username}: {acc.status_message}", f"token:{acc.id}")
        return _fail(db, acc, run, str(e), critical=True, api=api)
    except PermissionDeniedError as e:
        acc.status = "error"
        acc.status_message = f"Permessi insufficienti: {e.message}"
        _alert(db, acc, "sync_error", "critical", f"@{acc.username}: {acc.status_message}", f"perm:{acc.id}")
        return _fail(db, acc, run, str(e), api=api)
    except MetaAPIError as e:
        ctx.errors.append(str(e))
    except httpx.HTTPError as e:
        ctx.errors.append(f"Errore di rete: {e.__class__.__name__}")
    finally:
        api.close()

    run.api_calls = api.stats.calls
    run.finished_at = utcnow()
    if ctx.errors:
        run.status = "partial"
        run.message = redact("; ".join(ctx.errors))[:2000]
        _alert(db, acc, "sync_error", "warning", f"@{acc.username}: sincronizzazione parziale ({ctx.errors[0][:160]})",
               f"partial:{acc.id}:{meta_today()}")
    else:
        run.status = "ok"
        run.message = f"{api.stats.calls} chiamate API"
        if acc.status in ("error",):
            acc.status, acc.status_message = "connected", ""
    acc.last_synced_at = utcnow()
    run.details = {**(run.details or {}), "usage_pct": api.stats.max_usage_pct}
    return run


def _fail(db, acc, run, msg, critical=False, api=None) -> SyncRun:
    run.status = "error"
    run.message = redact(msg)[:2000]
    run.finished_at = utcnow()
    if api is not None:
        run.api_calls = api.stats.calls
    if not critical:
        _alert(db, acc, "sync_error", "warning", f"@{acc.username}: errore sincronizzazione ({run.message[:160]})",
               f"err:{acc.id}:{meta_today()}")
    log.error("Sync account %s fallita: %s", acc.id, run.message)
    return run


def _alert(db: Session, acc: IgAccount | None, kind: str, severity: str, message: str, dedupe: str):
    exists = db.scalar(select(Alert).where(Alert.dedupe_key == dedupe, Alert.resolved.is_(False)))
    if exists:
        return exists
    a = Alert(client_id=acc.client_id if acc else None, account_id=acc.id if acc else None,
              kind=kind, severity=severity, message=message, dedupe_key=dedupe)
    db.add(a)
    return a


def _upsert_day(db: Session, acc: IgAccount, d: date) -> AccountDailyMetric:
    row = db.scalar(select(AccountDailyMetric).where(AccountDailyMetric.account_id == acc.id, AccountDailyMetric.day == d))
    if row is None:
        row = AccountDailyMetric(account_id=acc.id, day=d)
        db.add(row)
        db.flush()
    return row


def _sync_profile(ctx: SyncContext, api: InstagramClient):
    a = ctx.acc
    if a.api_kind == "facebook_login":
        p = api.get(a.ig_user_id, {"fields": catalog.PROFILE_FIELDS_FB})
    else:
        p = api.me(catalog.PROFILE_FIELDS)
    a.username = p.get("username", a.username)
    a.name = p.get("name", a.name)
    a.account_type = p.get("account_type", a.account_type)
    a.profile_picture_url = p.get("profile_picture_url", a.profile_picture_url)
    a.followers_count = p.get("followers_count", a.followers_count)
    a.follows_count = p.get("follows_count", a.follows_count)
    a.media_count = p.get("media_count", a.media_count)
    if a.followers_count is not None:
        row = _upsert_day(ctx.db, a, meta_today())
        row.followers_total = a.followers_count  # snapshot: base per crescita netta reale


def _sync_account_days(ctx: SyncContext, api: InstagramClient, days: int):
    acc = ctx.acc
    today = meta_today()
    ok_seen: set[str] = set()
    unsup_all: dict[str, str] = {}
    for i in range(days, 0, -1):  # da ieri indietro (oggi è incompleto)
        d = today - timedelta(days=i)
        since, until = day_bounds(d)
        params = {"period": "day", "metric_type": "total_value", "since": since, "until": until}
        values, unsup = api.insights_with_probe(acc.ig_user_id, catalog.ACCOUNT_TOTAL_VALUE_METRICS, params,
                                                _known_unsupported(acc, "account") | set(unsup_all))
        unsup_all.update(unsup)
        row = _upsert_day(ctx.db, acc, d)
        for m, v in values.items():
            if hasattr(row, m) and not isinstance(v, (dict, list)):
                setattr(row, m, int(v) if v is not None else None)
                ok_seen.add(m)
        # follows_and_unfollows con breakdown follow_type
        for metric, bd in catalog.ACCOUNT_BREAKDOWN_METRICS.items():
            if metric in _known_unsupported(acc, "account") or metric in unsup_all:
                continue
            v2, u2 = api.insights_with_probe(acc.ig_user_id, [metric], {**params, "breakdown": bd})
            unsup_all.update(u2)
            fu = v2.get(metric)
            if isinstance(fu, dict):
                b = fu.get("breakdown", {})
                row.follows = b.get("FOLLOWER", 0)
                row.unfollows = b.get("NON_FOLLOWER", 0)
                ok_seen.add(metric)
    _record_avail(acc, "account", sorted(ok_seen), unsup_all)


def _sync_follower_count(ctx: SyncContext, api: InstagramClient):
    acc = ctx.acc
    if "follower_count" in _known_unsupported(acc, "account"):
        return
    today = meta_today()
    since, _ = day_bounds(today - timedelta(days=29))
    until, _ = day_bounds(today)
    values, unsup = api.insights_with_probe(acc.ig_user_id, ["follower_count"],
                                            {"period": "day", "since": since, "until": until})
    _record_avail(acc, "account", ["follower_count"] if values else [], unsup)
    series = values.get("follower_count")
    if isinstance(series, (int, float)):
        series = []
    for end_time, val in series or []:
        if end_time is None:
            continue
        d = parse_ig_time(end_time).astimezone(meta_tz()).date() - timedelta(days=1)
        row = _upsert_day(ctx.db, acc, d)
        row.new_followers = int(val or 0)


def _sync_audience(ctx: SyncContext, api: InstagramClient):
    """Pubblico (paesi, età, genere) da follower_demographics: aggiornato al massimo una volta a settimana."""
    acc = ctx.acc
    aud = dict(acc.audience or {})
    last = aud.get("fetched_at")
    if last and utcnow() - datetime.fromisoformat(last) < timedelta(days=7):
        return
    if "follower_demographics" in _known_unsupported(acc, "account"):
        return
    out: dict = {}
    unsup: dict[str, str] = {}
    for bd in ("country", "age", "gender"):
        try:
            data = api.get(f"{acc.ig_user_id}/insights", {"metric": "follower_demographics", "period": "lifetime",
                                                         "metric_type": "total_value", "timeframe": "this_month", "breakdown": bd})
        except MetaAPIError as e:
            if isinstance(e, (TokenInvalidError, PermissionDeniedError)):
                raise
            unsup["follower_demographics"] = e.message
            break
        from app.meta.client import parse_insights
        v = parse_insights(data).get("follower_demographics")
        if isinstance(v, dict):
            out[bd] = v.get("breakdown", {})
    _record_avail(acc, "account", ["follower_demographics"] if out else [], unsup)
    if out:
        out["fetched_at"] = utcnow().isoformat(timespec="seconds")
        acc.audience = out


def _backfill_followers(ctx: SyncContext):
    """Ricostruisce a ritroso il totale follower dei giorni senza snapshot: F(d-1) = F(d) - (follow_d - unfollow_d).

    Usato solo per lo storico precedente al collegamento; i valori sono marcati come stimati.
    """
    ctx.db.flush()
    rows = ctx.db.scalars(select(AccountDailyMetric).where(AccountDailyMetric.account_id == ctx.acc.id)
                          .order_by(AccountDailyMetric.day.desc())).all()
    known = None
    for r in rows:
        if r.followers_total is not None and not r.followers_estimated:
            known = r
            continue
        if known is None:
            continue
        if r.day != known.day - timedelta(days=1):
            break
        if known.day == meta_today() and known.follows is None:
            r.followers_total = known.followers_total  # oggi è parziale: lo snapshot approssima la chiusura di ieri
        elif known.follows is None or known.unfollows is None:
            break
        else:
            r.followers_total = known.followers_total - (known.follows - known.unfollows)
        r.followers_estimated = True
        known = r


def _download_thumb(ctx: SyncContext, media: Media, url: str | None):
    if not url or media.thumbnail_path:
        return
    try:
        with httpx.Client(transport=ctx.transport, timeout=20.0, follow_redirects=True) as h:
            r = h.get(url)
        if r.status_code == 200 and r.content:
            ext = ".jpg"
            ct = r.headers.get("content-type", "")
            if "png" in ct:
                ext = ".png"
            path = get_settings().media_dir / f"{media.ig_media_id}{ext}"
            path.write_bytes(r.content)
            media.thumbnail_path = str(path.name)
    except httpx.HTTPError:
        pass  # anteprima non essenziale


def _upsert_media(ctx: SyncContext, item: dict) -> Media:
    db, acc = ctx.db, ctx.acc
    m = db.scalar(select(Media).where(Media.ig_media_id == str(item["id"])))
    if m is None:
        ts = to_naive_utc(parse_ig_time(item["timestamp"]))
        m = Media(account_id=acc.id, ig_media_id=str(item["id"]), media_type=item.get("media_type", "IMAGE"),
                  media_product_type=item.get("media_product_type", "FEED"),
                  format=catalog.content_format(item.get("media_product_type"), item.get("media_type")),
                  timestamp=ts)
        # follower al momento della pubblicazione (per ER su follower)
        row = db.scalar(select(AccountDailyMetric).where(
            AccountDailyMetric.account_id == acc.id,
            AccountDailyMetric.day <= ts.date(),
            AccountDailyMetric.followers_total.is_not(None)).order_by(AccountDailyMetric.day.desc()))
        m.followers_at_publish = row.followers_total if row else acc.followers_count
        db.add(m)
        db.flush()
    m.caption = item.get("caption") or ""
    m.permalink = item.get("permalink") or m.permalink
    m.like_count = item.get("like_count", m.like_count)
    m.comments_count = item.get("comments_count", m.comments_count)
    children = (item.get("children") or {}).get("data") or []
    if children:
        m.children_count = len(children)
    thumb = item.get("thumbnail_url") or (item.get("media_url") if item.get("media_type") == "IMAGE" else None)
    if not thumb and children:
        c0 = children[0]
        thumb = c0.get("thumbnail_url") or c0.get("media_url")
    _download_thumb(ctx, m, thumb)
    return m


def _sync_media(ctx: SyncContext, api: InstagramClient, max_items: int):
    for item in api.media_list(ctx.acc.ig_user_id, catalog.MEDIA_FIELDS, max_items=max_items):
        if item.get("media_product_type") == "AD":
            continue
        _upsert_media(ctx, item)


def _needs_refresh(m: Media, now: datetime, only_recent: bool) -> bool:
    age = now - m.timestamp
    if m.format == "STORY":
        return age <= timedelta(hours=24)  # insights storie disponibili solo per 24h
    if only_recent:
        return age <= timedelta(hours=72)
    if age <= timedelta(days=30):
        return True
    last = m.insights_updated_at
    if age <= timedelta(days=90):
        return last is None or now - last > timedelta(days=7)
    return last is None


def fetch_media_insights(ctx: SyncContext, api: InstagramClient, m: Media, now: datetime):
    acc = ctx.acc
    key = catalog.media_product_key(m.media_product_type, m.media_type)
    scope = f"media_{key}"
    metrics = [x for x in catalog.MEDIA_METRICS[key] if x not in ("profile_activity", "navigation")]
    try:
        values, unsup = api.insights_with_probe(m.ig_media_id, metrics, {}, _known_unsupported(acc, scope))
        extra: dict = {}
        if "profile_activity" in catalog.MEDIA_METRICS[key] and "profile_activity" not in _known_unsupported(acc, scope):
            v2, u2 = api.insights_with_probe(m.ig_media_id, ["profile_activity"], {"breakdown": "action_type"})
            unsup.update(u2)
            extra = v2
        _record_avail(acc, scope, [k for k in values] + list(extra), unsup)
    except MetaAPIError as e:
        if isinstance(e, (TokenInvalidError, PermissionDeniedError)):
            raise
        # errori tipici: media creato prima della conversione a Business, storie scadute, <5 viewers
        m.insights_error = redact(str(e))[:500]
        return
    for metric, col in catalog.MEDIA_METRIC_TO_COLUMN.items():
        if metric in values and not isinstance(values[metric], (dict, list)):
            setattr(m, col, values[metric])
    pa = extra.get("profile_activity")
    if isinstance(pa, dict):
        m.bio_link_clicks = pa.get("breakdown", {}).get("BIO_LINK_CLICKED", 0)
        values["profile_activity"] = pa.get("total")
        values["bio_link_clicks"] = m.bio_link_clicks
    m.insights_updated_at = now
    m.insights_error = ""
    age_h = max(0.0, (now - m.timestamp).total_seconds() / 3600)
    snap_vals = {k: v for k, v in values.items() if not isinstance(v, (dict, list))}
    ctx.db.add(MediaInsightSnapshot(media_id=m.id, captured_at=now, age_hours=round(age_h, 2), values=snap_vals))


def _sync_media_insights(ctx: SyncContext, api: InstagramClient, now: datetime | None, only_recent: bool):
    now = now or utcnow()
    media = ctx.db.scalars(select(Media).where(Media.account_id == ctx.acc.id, Media.format != "STORY")).all()
    for m in media:
        if _needs_refresh(m, now, only_recent):
            fetch_media_insights(ctx, api, m, now)


def _sync_stories(ctx: SyncContext, api: InstagramClient, now: datetime | None):
    now = now or utcnow()
    try:
        items = api.stories(ctx.acc.ig_user_id, "id,media_type,media_product_type,media_url,thumbnail_url,permalink,timestamp,caption")
    except MetaAPIError as e:
        if isinstance(e, (TokenInvalidError, PermissionDeniedError)):
            raise
        ctx.errors.append(f"storie: {e}")
        return
    for item in items:
        item.setdefault("media_product_type", "STORY")
        m = _upsert_media(ctx, item)
        fetch_media_insights(ctx, api, m, now)


# ---------------------------------------------------------------- totali di periodo
def fetch_period_totals(db: Session, acc: IgAccount, start: date, end: date,
                        transport: httpx.BaseTransport | None = None) -> dict[str, int | None]:
    """Reach/accounts_engaged deduplicati sull'intero periodo (non sommabili dai giorni)."""
    out: dict[str, int | None] = {}
    if acc.status not in ("connected",):
        return out
    try:
        token = decrypt(acc.token_encrypted)
    except Exception:  # noqa: BLE001
        return out
    since, _ = day_bounds(start)
    _, until = day_bounds(end)
    try:
        with InstagramClient(token, transport=transport, kind=acc.api_kind) as api:
            values, _uns = api.insights_with_probe(
                acc.ig_user_id, catalog.PERIOD_DEDUP_METRICS,
                {"period": "day", "metric_type": "total_value", "since": since, "until": until},
                _known_unsupported(acc, "account"))
    except MetaAPIError as e:
        log.warning("Totali periodo non disponibili per %s: %s", acc.id, e)
        return out
    for metric, v in values.items():
        if isinstance(v, (dict, list)):
            continue
        row = db.scalar(select(PeriodMetric).where(PeriodMetric.account_id == acc.id, PeriodMetric.start == start,
                                                   PeriodMetric.end == end, PeriodMetric.metric == metric))
        if row is None:
            row = PeriodMetric(account_id=acc.id, start=start, end=end, metric=metric)
            db.add(row)
        row.value = v
        row.fetched_at = utcnow()
        out[metric] = v
    return out


def stored_period_totals(db: Session, acc: IgAccount, start: date, end: date) -> dict[str, int | None]:
    rows = db.scalars(select(PeriodMetric).where(PeriodMetric.account_id == acc.id, PeriodMetric.start == start,
                                                 PeriodMetric.end == end)).all()
    return {r.metric: r.value for r in rows}


def thumb_path(m: Media) -> Path | None:
    if not m.thumbnail_path:
        return None
    p = get_settings().media_dir / m.thumbnail_path
    return p if p.exists() else None
