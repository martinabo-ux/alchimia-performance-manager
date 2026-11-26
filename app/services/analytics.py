"""Motore di analisi deterministico.

Tutti i numeri che compaiono nei report nascono qui (mai dal modello AI).
Il modello AI riceve questi fatti e li interpreta; non può introdurre numeri nuovi.

DEFINIZIONI (mostrate anche nella UI e nei report):
  Interazioni           = total_interactions (Meta) se disponibile, altrimenti like + commenti + salvataggi + condivisioni
  Engagement rate (ER)  = Interazioni / Copertura x 100           [metrica principale, "ER su copertura"]
  ER su follower        = Interazioni / Follower alla pubblicazione x 100   [per confronto con benchmark di mercato]
  Tasso di interesse    = (Salvataggi + Condivisioni) / Copertura x 100
  Tasso visite profilo  = Visite al profilo / Copertura x 100
  Tasso conversione*    = (Nuovi follow + Click link in bio) / Copertura x 100   (*proxy: l'API non traccia vendite)
  Indice (100 = norma)  = valore del contenuto / mediana dei contenuti dello stesso cliente x 100
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from statistics import median
from typing import Any, Callable, Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.meta.catalog import FORMAT_LABELS
from app.models import AccountDailyMetric, Client, IgAccount, Media, utcnow

WEEKDAYS_IT = ["lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica"]


# ======================================================================= KPI contenuto
def _n(*vals):
    """Prima tra le alternative non None."""
    for v in vals:
        if v is not None:
            return v
    return None


def m_likes(m: Media):
    return _n(m.likes, m.like_count)


def m_comments(m: Media):
    return _n(m.comments, m.comments_count)


def m_interactions(m: Media) -> int | None:
    if m.total_interactions is not None:
        return m.total_interactions
    parts = [m_likes(m), m_comments(m), m.saved, m.shares]
    if all(p is None for p in parts):
        return None
    return sum(p or 0 for p in parts)


def _ratio(num, den, scale=100.0):
    if num is None or not den:
        return None
    return num / den * scale


def er_reach(m: Media):
    return _ratio(m_interactions(m), m.reach)


def er_followers(m: Media):
    return _ratio(m_interactions(m), m.followers_at_publish)


def interest_rate(m: Media):
    if m.saved is None and m.shares is None:
        return None
    return _ratio((m.saved or 0) + (m.shares or 0), m.reach)


def profile_visit_rate(m: Media):
    return _ratio(m.profile_visits, m.reach)


def conversion_rate(m: Media):
    if m.follows is None and m.bio_link_clicks is None:
        return None
    return _ratio((m.follows or 0) + (m.bio_link_clicks or 0), m.reach)


@dataclass(frozen=True)
class Objective:
    key: str
    label: str
    description: str
    fn: Callable[[Media], float | None]
    unit: str = ""


OBJECTIVES: list[Objective] = [
    Objective("visibilita", "Visibilità", "copertura (account raggiunti)", lambda m: m.reach),
    Objective("interazione", "Interazione", "engagement rate su copertura", er_reach, "%"),
    Objective("interesse", "Interesse", "salvataggi + condivisioni su copertura", interest_rate, "%"),
    Objective("visite_profilo", "Visite al profilo", "visite al profilo su copertura", profile_visit_rate, "%"),
    Objective("conversione", "Conversione (proxy)", "nuovi follow + click link in bio su copertura", conversion_rate, "%"),
]
OBJ_BY_KEY = {o.key: o for o in OBJECTIVES}


def safe_median(vals: Iterable[float | None]) -> float | None:
    v = [x for x in vals if x is not None and not (isinstance(x, float) and math.isnan(x))]
    return median(v) if v else None


def pct_change(cur, prev) -> float | None:
    if cur is None or prev is None or prev == 0:
        return None
    return (cur - prev) / abs(prev) * 100


# ======================================================================= contenuti del cliente
def client_accounts(db: Session, client: Client) -> list[IgAccount]:
    return list(db.scalars(select(IgAccount).where(IgAccount.client_id == client.id)).all())


def client_media(db: Session, client: Client, start: datetime | None = None, end: datetime | None = None,
                 include_stories: bool = False) -> list[Media]:
    q = select(Media).join(IgAccount).where(IgAccount.client_id == client.id)
    if start:
        q = q.where(Media.timestamp >= start)
    if end:
        q = q.where(Media.timestamp < end)
    if not include_stories:
        q = q.where(Media.format != "STORY")
    return list(db.scalars(q.order_by(Media.timestamp.desc())).all())


@dataclass
class Baseline:
    """Mediane di riferimento per obiettivo, calcolate sugli ultimi N giorni (escluso il periodo analizzato se richiesto)."""

    overall: dict[str, float | None]
    by_format: dict[str, dict[str, float | None]]
    n: int
    n_by_format: dict[str, int]

    def ref(self, objective: str, fmt: str | None = None, min_n: int = 4) -> float | None:
        if fmt and self.n_by_format.get(fmt, 0) >= min_n:
            return self.by_format.get(fmt, {}).get(objective)
        return self.overall.get(objective)


def build_baseline(media: list[Media]) -> Baseline:
    media = [m for m in media if m.reach is not None]
    overall = {o.key: safe_median(o.fn(m) for m in media) for o in OBJECTIVES}
    groups: dict[str, list[Media]] = defaultdict(list)
    for m in media:
        groups[m.format].append(m)
    by_format = {f: {o.key: safe_median(o.fn(m) for m in ms) for o in OBJECTIVES} for f, ms in groups.items()}
    return Baseline(overall=overall, by_format=by_format, n=len(media), n_by_format={f: len(v) for f, v in groups.items()})


def baseline_for(db: Session, client: Client, until: datetime, days: int = 90) -> Baseline:
    """Baseline = contenuti pubblicati nei `days` giorni precedenti a `until` (esclusi i contenuti con meno di 48h)."""
    ref_media = client_media(db, client, until - timedelta(days=days), until - timedelta(hours=48))
    return build_baseline(ref_media)


@dataclass
class ContentScore:
    media: Media
    values: dict[str, float | None]
    index_overall: dict[str, float | None]  # vs mediana di tutti i contenuti
    index_format: dict[str, float | None]  # vs mediana dello stesso formato
    composite: float | None
    strengths: list[str] = field(default_factory=list)
    weaknesses: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        m = self.media
        t = m.tags
        return {
            "media_id": m.id,
            "ig_media_id": m.ig_media_id,
            "date": m.timestamp.strftime("%Y-%m-%d %H:%M"),
            "weekday": WEEKDAYS_IT[m.timestamp.weekday()],
            "format": m.format,
            "format_label": FORMAT_LABELS.get(m.format, m.format),
            "caption_excerpt": (m.caption or "")[:160],
            "permalink": m.permalink,
            "thumbnail": m.thumbnail_path,
            "topic": t.topic if t else "",
            "pillar": t.pillar if t else "",
            "intent": t.intent if t else "",
            "hook_type": t.hook_type if t else "",
            "hook_text": t.hook_text if t else "",
            "cta_type": t.cta_type if t else "",
            "people_presence": t.people_presence if t else "",
            "communication_style": t.communication_style if t else "",
            "duration_sec": m.duration_sec,
            "views": m.views,
            "reach": m.reach,
            "likes": m_likes(m),
            "comments": m_comments(m),
            "saved": m.saved,
            "shares": m.shares,
            "interactions": m_interactions(m),
            "profile_visits": m.profile_visits,
            "follows": m.follows,
            "bio_link_clicks": m.bio_link_clicks,
            "avg_watch_time_s": round(m.avg_watch_time_ms / 1000, 1) if m.avg_watch_time_ms else None,
            "er_reach": _r(self.values.get("interazione")),
            "er_followers": _r(er_followers(m)),
            "interest_rate": _r(self.values.get("interesse")),
            "profile_visit_rate": _r(self.values.get("visite_profilo")),
            "conversion_rate": _r(self.values.get("conversione")),
            "index": {k: _r(v, 0) for k, v in self.index_overall.items()},
            "index_format": {k: _r(v, 0) for k, v in self.index_format.items()},
            "composite": _r(self.composite, 0),
            "strengths": self.strengths,
            "weaknesses": self.weaknesses,
            "age_days": round((utcnow() - m.timestamp).total_seconds() / 86400, 1),
        }


def _r(v, nd=2):
    if v is None:
        return None
    return round(v, nd) if nd else int(round(v))


def score_content(m: Media, base: Baseline) -> ContentScore:
    values = {o.key: o.fn(m) for o in OBJECTIVES}
    idx_all: dict[str, float | None] = {}
    idx_fmt: dict[str, float | None] = {}
    for o in OBJECTIVES:
        v = values[o.key]
        ref = base.overall.get(o.key)
        idx_all[o.key] = (v / ref * 100) if (v is not None and ref) else None
        rf = base.ref(o.key, m.format)
        idx_fmt[o.key] = (v / rf * 100) if (v is not None and rf) else None
    avail = [x for x in idx_fmt.values() if x is not None]
    # media geometrica: un singolo valore estremo non domina la classifica
    composite = math.exp(sum(math.log(max(x, 1)) for x in avail) / len(avail)) if avail else None
    strengths = [OBJ_BY_KEY[k].label for k, v in idx_fmt.items() if v is not None and v >= 125]
    weaknesses = [OBJ_BY_KEY[k].label for k, v in idx_fmt.items() if v is not None and v <= 75]
    return ContentScore(m, values, idx_all, idx_fmt, composite, strengths, weaknesses)


# ======================================================================= confronto "a parità di età"
def value_at_age(m: Media, metric: str, age_h: float, tolerance: float = 0.5) -> float | None:
    best, best_diff = None, None
    for s in m.snapshots:
        diff = abs(s.age_hours - age_h)
        if diff <= max(6.0, age_h * tolerance) and metric in (s.values or {}):
            if best_diff is None or diff < best_diff:
                best, best_diff = s.values[metric], diff
    return best


def compare_recent_post(m: Media, peers: list[Media], metric: str = "reach", n_peers: int = 10) -> dict[str, Any] | None:
    """Confronta un contenuto recente con gli ultimi N dello stesso formato, alla stessa età quando possibile."""
    current = getattr(m, metric, None)
    if current is None:
        return None
    age_h = (utcnow() - m.timestamp).total_seconds() / 3600
    same = [p for p in peers if p.format == m.format and p.id != m.id and p.timestamp < m.timestamp][:n_peers]
    if len(same) < 3:
        return None
    aged = [value_at_age(p, metric, age_h) for p in same]
    aged_valid = [a for a in aged if a is not None]
    if len(aged_valid) >= 3:
        ref, method = median(aged_valid), "stessa età"
    else:
        ref, method = safe_median(getattr(p, metric) for p in same), "valori finali (confronto prudente)"
    if not ref:
        return None
    return {"metric": metric, "value": current, "reference": ref, "delta_pct": (current - ref) / ref * 100,
            "n_peers": len(same), "method": method, "age_hours": round(age_h, 1)}


# ======================================================================= metriche di periodo (account)
SUM_FIELDS = ["views", "total_interactions", "likes", "comments", "saves", "shares", "replies", "reposts",
              "profile_views", "profile_links_taps", "new_followers", "follows", "unfollows"]


def daily_rows(db: Session, accounts: list[IgAccount], start: date, end: date) -> list[AccountDailyMetric]:
    ids = [a.id for a in accounts]
    if not ids:
        return []
    return list(db.scalars(select(AccountDailyMetric).where(
        AccountDailyMetric.account_id.in_(ids), AccountDailyMetric.day >= start, AccountDailyMetric.day <= end
    ).order_by(AccountDailyMetric.day)).all())


def _followers_at(db: Session, acc: IgAccount, d: date, before: bool = True) -> int | None:
    q = select(AccountDailyMetric).where(AccountDailyMetric.account_id == acc.id,
                                         AccountDailyMetric.followers_total.is_not(None))
    q = q.where(AccountDailyMetric.day <= d).order_by(AccountDailyMetric.day.desc()) if before else \
        q.where(AccountDailyMetric.day >= d).order_by(AccountDailyMetric.day)
    row = db.scalar(q.limit(1))
    return row.followers_total if row else None


def period_summary(db: Session, client: Client, start: date, end: date,
                   period_totals: dict[int, dict[str, int | None]] | None = None) -> dict[str, Any]:
    """Riepilogo account per periodo [start, end] (inclusi)."""
    accounts = client_accounts(db, client)
    rows = daily_rows(db, accounts, start, end)
    out: dict[str, Any] = {"start": start.isoformat(), "end": end.isoformat(), "days_with_data": len({r.day for r in rows})}
    for f in SUM_FIELDS:
        vals = [_val(r, f) for r in rows if _val(r, f) is not None]
        out[f] = sum(vals) if vals else None
    # visite al profilo: se la metrica account non è fornita da Meta, somma delle visite generate dai contenuti del periodo
    out["profile_views_source"] = "account"
    if out["profile_views"] is None:
        from datetime import datetime as _dt, time as _t
        pm = client_media(db, client, _dt.combine(start, _t.min), _dt.combine(end + timedelta(days=1), _t.min), include_stories=True)
        pv = [m.profile_visits for m in pm if m.profile_visits is not None]
        if pv:
            out["profile_views"], out["profile_views_source"] = sum(pv), "contenuti"
    # copertura: deduplicata da Meta se disponibile, altrimenti somma giornaliera (sovrastima)
    reach_dedup = None
    if period_totals:
        vals = [pt.get("reach") for pt in period_totals.values() if pt.get("reach") is not None]
        reach_dedup = sum(vals) if vals else None
    daily_reach = [r.reach for r in rows if r.reach is not None]
    out["reach"] = reach_dedup if reach_dedup is not None else (sum(daily_reach) if daily_reach else None)
    out["reach_is_deduplicated"] = reach_dedup is not None
    out["reach_daily_avg"] = (sum(daily_reach) / len(daily_reach)) if daily_reach else None
    # follower
    f_start = sum(filter(None, [_followers_at(db, a, start - timedelta(days=1)) or _followers_at(db, a, start, before=False) for a in accounts])) or None
    f_end = sum(filter(None, [_followers_at(db, a, end) for a in accounts])) or None
    out["followers_start"], out["followers_end"] = f_start, f_end
    out["net_followers"] = (f_end - f_start) if (f_start is not None and f_end is not None) else None
    out["followers_growth_pct"] = pct_change(f_end, f_start)
    if out["unfollows"] is not None:
        out["lost_followers"], out["lost_followers_estimated"] = out["unfollows"], False
    elif out["new_followers"] is not None and out["net_followers"] is not None:
        out["lost_followers"] = max(0, out["new_followers"] - out["net_followers"])
        out["lost_followers_estimated"] = True
    else:
        out["lost_followers"], out["lost_followers_estimated"] = None, None
    inter = out["total_interactions"]
    if inter is None:
        parts = [out.get(k) for k in ("likes", "comments", "saves", "shares")]
        inter = sum(p or 0 for p in parts) if any(p is not None for p in parts) else None
        out["total_interactions"] = inter
    if out["reach_is_deduplicated"]:
        out["er_reach"] = _ratio(inter, out["reach"])
        out["er_method"] = "interazioni del periodo / copertura deduplicata del periodo"
    else:
        # senza copertura deduplicata: media degli ER giornalieri (interazioni del giorno / copertura del giorno)
        daily = [r.total_interactions / r.reach * 100 for r in rows if r.total_interactions is not None and r.reach]
        out["er_reach"] = sum(daily) / len(daily) if daily else None
        out["er_method"] = "media degli ER giornalieri (copertura deduplicata non disponibile)"
    out["er_followers"] = _ratio(inter, f_end)
    out["series"] = _series(rows)
    return out


def _val(r: AccountDailyMetric, f: str):
    """Nuovi follower: follower_count (solo ultimi 30 giorni via API) altrimenti follows da follows_and_unfollows."""
    if f == "new_followers" and r.new_followers is None:
        return r.follows
    return getattr(r, f)


def _series(rows: list[AccountDailyMetric]) -> dict[str, list]:
    by_day: dict[date, dict[str, float]] = defaultdict(dict)
    for r in rows:
        d = by_day[r.day]
        for f in ["views", "reach", "total_interactions", "profile_views", "new_followers", "followers_total", "follows", "unfollows"]:
            v = _val(r, f)
            if v is not None:
                d[f] = d.get(f, 0) + v
    days = sorted(by_day)
    return {"days": [d.isoformat() for d in days],
            **{f: [by_day[d].get(f) for d in days] for f in ["views", "reach", "total_interactions", "profile_views",
                                                              "new_followers", "followers_total", "follows", "unfollows"]}}


def compare_summaries(cur: dict, prev: dict) -> dict[str, float | None]:
    keys = ["views", "reach", "total_interactions", "likes", "comments", "saves", "shares", "profile_views",
            "profile_links_taps", "new_followers", "net_followers", "er_reach", "lost_followers"]
    return {k: pct_change(cur.get(k), prev.get(k)) for k in keys}


# ======================================================================= anomalie
ANOMALY_METRICS = {"views": "visualizzazioni", "reach": "copertura", "total_interactions": "interazioni",
                   "profile_views": "visite al profilo", "new_followers": "nuovi follower"}


def detect_anomalies(db: Session, client: Client, day: date, window: int = 28) -> list[dict]:
    """Z-score robusto (mediana/MAD) sul giorno `day` rispetto ai `window` giorni precedenti."""
    accounts = client_accounts(db, client)
    out = []
    for acc in accounts:
        rows = daily_rows(db, [acc], day - timedelta(days=window), day)
        hist = [r for r in rows if r.day < day]
        cur = next((r for r in rows if r.day == day), None)
        if cur is None or len(hist) < 10:
            continue
        for f, label in ANOMALY_METRICS.items():
            x = getattr(cur, f)
            h = [getattr(r, f) for r in hist if getattr(r, f) is not None]
            if x is None or len(h) < 10:
                continue
            med = median(h)
            mad = median([abs(v - med) for v in h]) or 0
            if med < 20:  # volumi troppo bassi per parlare di anomalia
                continue
            z = 0.6745 * (x - med) / mad if mad else (0 if x == med else math.copysign(10, x - med))
            delta = (x - med) / med * 100
            if abs(z) >= 3 and abs(delta) >= 30:
                out.append({"account": acc.username, "metric": f, "label": label, "value": x, "median": med,
                            "delta_pct": round(delta, 1), "z": round(z, 1), "direction": "up" if x > med else "down",
                            "day": day.isoformat()})
        # perdita netta di follower significativa
        f_prev = _followers_at(db, acc, day - timedelta(days=1))
        f_cur = cur.followers_total
        if f_prev and f_cur is not None and f_cur - f_prev < 0 and abs(f_cur - f_prev) >= max(10, f_prev * 0.005):
            out.append({"account": acc.username, "metric": "followers_total", "label": "follower", "value": f_cur - f_prev,
                        "median": 0, "delta_pct": round((f_cur - f_prev) / f_prev * 100, 2), "z": None, "direction": "down",
                        "day": day.isoformat()})
    return out


# ======================================================================= gruppi (format, argomenti, ...)
def _bucket_hour(h: int) -> str:
    return "06-10" if 6 <= h < 10 else "10-13" if h < 13 else "13-17" if h < 17 else "17-20" if h < 20 else "20-24" if h < 24 and h >= 20 else "00-06"


def _bucket_duration(s: float | None) -> str | None:
    if s is None:
        return None
    return "<15s" if s < 15 else "15-30s" if s < 30 else "30-60s" if s < 60 else ">60s"


def _bucket_caption(c: str) -> str:
    n = len(c or "")
    return "breve (<150)" if n < 150 else "media (150-600)" if n < 600 else "lunga (>600)"


DIMENSIONS: dict[str, tuple[str, Callable[[Media], str | None]]] = {
    "format": ("Formato", lambda m: FORMAT_LABELS.get(m.format, m.format)),
    "intent": ("Tipologia di contenuto", lambda m: m.tags.intent if m.tags and m.tags.intent else None),
    "pillar": ("Rubrica/pilastro", lambda m: m.tags.pillar if m.tags and m.tags.pillar else None),
    "topic": ("Argomento", lambda m: m.tags.topic if m.tags and m.tags.topic else None),
    "hook_type": ("Tipo di hook", lambda m: m.tags.hook_type if m.tags and m.tags.hook_type else None),
    "communication_style": ("Stile di comunicazione", lambda m: m.tags.communication_style if m.tags and m.tags.communication_style else None),
    "people_presence": ("Presenza di persone", lambda m: m.tags.people_presence if m.tags and m.tags.people_presence else None),
    "cta_type": ("CTA", lambda m: m.tags.cta_type if m.tags and m.tags.cta_type else None),
    "weekday": ("Giorno di pubblicazione", lambda m: WEEKDAYS_IT[_local(m.timestamp).weekday()]),
    "hour": ("Fascia oraria", lambda m: _bucket_hour(_local(m.timestamp).hour)),
    "duration": ("Durata Reel", lambda m: _bucket_duration(m.duration_sec) if m.format == "REEL" else None),
    "caption_length": ("Lunghezza didascalia", lambda m: _bucket_caption(m.caption)),
}


def _local(dt: datetime) -> datetime:
    from zoneinfo import ZoneInfo

    from app.config import get_settings
    return dt.replace(tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo(get_settings().timezone))


def group_performance(scores: list[ContentScore], dim: str) -> list[dict]:
    """Prestazioni mediane (indice 100 = norma del cliente) per ciascun valore di una dimensione."""
    _, fn = DIMENSIONS[dim]
    groups: dict[str, list[ContentScore]] = defaultdict(list)
    for s in scores:
        k = fn(s.media)
        if k:
            groups[k].append(s)
    out = []
    for k, ss in groups.items():
        row = {"value": k, "n": len(ss)}
        for o in OBJECTIVES:
            row[o.key] = _r(safe_median(s.index_overall.get(o.key) for s in ss), 0)
        row["reach_median"] = _r(safe_median(s.media.reach for s in ss), 0)
        row["er_median"] = _r(safe_median(s.values.get("interazione") for s in ss))
        row["interest_median"] = _r(safe_median(s.values.get("interesse") for s in ss))
        out.append(row)
    out.sort(key=lambda r: (-(r.get("visibilita") or 0)))
    return out


@dataclass
class Pattern:
    dimension: str
    dimension_label: str
    value: str
    objective: str
    objective_label: str
    lift_pct: float
    n_group: int
    n_rest: int
    hit_rate: float  # quota del gruppo sopra la mediana complessiva
    confidence: str  # forte | moderata | indicativa

    def sentence(self) -> str:
        direction = "in più" if self.lift_pct > 0 else "in meno"
        return (f"{self.dimension_label} = «{self.value}»: {abs(self.lift_pct):.0f}% {direction} di "
                f"{OBJ_BY_KEY[self.objective].description} rispetto agli altri contenuti "
                f"(mediana, {self.n_group} contenuti vs {self.n_rest}; confidenza {self.confidence}).")

    def as_dict(self):
        return {**self.__dict__, "lift_pct": round(self.lift_pct, 1), "hit_rate": round(self.hit_rate, 2),
                "sentence": self.sentence()}


def learn_patterns(scores: list[ContentScore], min_n: int = 3, min_lift: float = 15.0) -> list[Pattern]:
    """Apprendimento per cliente: quali caratteristiche si associano a risultati migliori/peggiori per ogni obiettivo.

    Correlazioni osservate, non relazioni causali: i report lo dichiarano esplicitamente.
    """
    patterns: list[Pattern] = []
    for dim, (label, fn) in DIMENSIONS.items():
        groups: dict[str, list[ContentScore]] = defaultdict(list)
        for s in scores:
            k = fn(s.media)
            if k:
                groups[k].append(s)
        if len(groups) < 2:
            continue
        for value, ss in groups.items():
            rest = [s for s in scores if s not in ss and fn(s.media)]
            if len(ss) < min_n or len(rest) < min_n:
                continue
            for o in OBJECTIVES:
                g = [s.values[o.key] for s in ss if s.values.get(o.key) is not None]
                r = [s.values[o.key] for s in rest if s.values.get(o.key) is not None]
                if len(g) < min_n or len(r) < min_n:
                    continue
                mg, mr = median(g), median(r)
                if not mr:
                    continue
                lift = (mg - mr) / mr * 100
                if abs(lift) < min_lift:
                    continue
                overall = median(g + r)
                hit = sum(1 for x in g if (x > overall if lift > 0 else x < overall)) / len(g)
                if len(g) >= 8 and len(r) >= 8 and hit >= 0.7:
                    conf = "forte"
                elif len(g) >= 5 and hit >= 0.6:
                    conf = "moderata"
                else:
                    conf = "indicativa"
                patterns.append(Pattern(dim, label, value, o.key, o.label, lift, len(g), len(r), hit, conf))
    rank = {"forte": 0, "moderata": 1, "indicativa": 2}
    patterns.sort(key=lambda p: (rank[p.confidence], -abs(p.lift_pct)))
    return patterns


def content_roles(scores: list[ContentScore]) -> dict[str, list[dict]]:
    """Per ogni obiettivo, i contenuti che lo servono meglio: visibilità, interazione, interesse, profilo, conversione."""
    out = {}
    for o in OBJECTIVES:
        ranked = sorted([s for s in scores if s.index_format.get(o.key) is not None],
                        key=lambda s: -(s.index_format[o.key] or 0))
        out[o.key] = [{"media_id": s.media.id, "format": s.media.format, "index": _r(s.index_format[o.key], 0),
                       "caption_excerpt": (s.media.caption or "")[:90]} for s in ranked[:3]]
    return out


def posting_frequency(media: list[Media], weeks: int = 8, now: datetime | None = None) -> list[dict]:
    now = now or utcnow()
    out = []
    for w in range(weeks, 0, -1):
        start = now - timedelta(days=7 * w)
        end = start + timedelta(days=7)
        wk = [m for m in media if start <= m.timestamp < end]
        out.append({"week_start": start.date().isoformat(), "posts": len(wk),
                    "by_format": {f: sum(1 for m in wk if m.format == f) for f in ("REEL", "CAROUSEL", "IMAGE")},
                    "reach_median": _r(safe_median(m.reach for m in wk), 0)})
    return out


def format_mix(media: list[Media]) -> dict[str, float]:
    feed = [m for m in media if m.format in ("REEL", "CAROUSEL", "IMAGE")]
    if not feed:
        return {}
    return {f: round(sum(1 for m in feed if m.format == f) / len(feed) * 100, 0) for f in ("REEL", "CAROUSEL", "IMAGE")}


# ======================================================================= vista comparativa clienti
def client_health(db: Session, client: Client, today: date) -> dict[str, Any]:
    """Indicatori normalizzati per confrontare clienti di dimensioni diverse."""
    cur = period_summary(db, client, today - timedelta(days=7), today - timedelta(days=1))
    prev = period_summary(db, client, today - timedelta(days=14), today - timedelta(days=8))
    m30 = client_media(db, client, utcnow() - timedelta(days=30))
    base = baseline_for(db, client, utcnow(), 120)
    recent_scores = [score_content(m, base) for m in client_media(db, client, utcnow() - timedelta(days=14), utcnow() - timedelta(hours=48))]
    momentum = safe_median(s.composite for s in recent_scores)
    accounts = client_accounts(db, client)
    followers = sum(a.followers_count or 0 for a in accounts) or None
    return {
        "client_id": client.id,
        "name": client.name,
        "followers": followers,
        "growth_7d_pct": cur.get("followers_growth_pct"),
        "net_7d": cur.get("net_followers"),
        "views_7d": cur.get("views"),
        "views_delta_pct": pct_change(cur.get("views"), prev.get("views")),
        "reach_7d": cur.get("reach"),
        "reach_delta_pct": pct_change(cur.get("reach"), prev.get("reach")),
        "reach_rate": _ratio(cur.get("reach_daily_avg"), followers),  # copertura media giornaliera / follower
        "interactions_7d": cur.get("total_interactions"),
        "interactions_delta_pct": pct_change(cur.get("total_interactions"), prev.get("total_interactions")),
        "er_median_30d": _r(safe_median(er_reach(m) for m in m30)),
        "posts_30d": len(m30),
        "momentum_index": _r(momentum, 0),  # 100 = in linea con la propria norma
        "series_followers": cur["series"].get("followers_total", []),
        "series_reach": cur["series"].get("reach", []),
    }
