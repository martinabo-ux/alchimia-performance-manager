"""Costruzione dei report: fatti calcolati (data) + interpretazione (narrative).

kind:
  daily_digest     riepilogo operativo quotidiano per l'agenzia (tutti i clienti)
  weekly           report settimanale interno per cliente (sezioni A-E)
  monthly_client   report mensile per il cliente (bozza -> approvazione -> invio)
  monthly_internal analisi strategica interna approfondita
  ped              raccomandazioni per il piano editoriale del mese successivo
"""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, time, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.meta.catalog import FORMAT_LABELS
from app.models import Client, Report
from app.services import ai
from app.services import analytics as an
from app.services.sync import fetch_period_totals, stored_period_totals
from app.services.tagging import _client_profile_text

log = logging.getLogger("alchimia.reports")
PLURALS = {"Reel": "Reel", "Carosello": "caroselli", "Post statico": "post statici", "Storia": "storie", "Video": "video"}
MONTHS_IT = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre",
             "ottobre", "novembre", "dicembre"]


# ======================================================================= utilità
def local_range_to_utc(start: date, end: date) -> tuple[datetime, datetime]:
    tz = ZoneInfo(get_settings().timezone)
    s = datetime.combine(start, time.min, tzinfo=tz).astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
    e = datetime.combine(end + timedelta(days=1), time.min, tzinfo=tz).astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
    return s, e


def month_bounds(d: date) -> tuple[date, date]:
    start = d.replace(day=1)
    nxt = (start + timedelta(days=32)).replace(day=1)
    return start, nxt - timedelta(days=1)


def month_label(d: date) -> str:
    return f"{MONTHS_IT[d.month - 1]} {d.year}"


def _p(v: float | None, signed: bool = True) -> str:
    if v is None:
        return "n/d"
    return f"{'+' if signed and v >= 0 else ''}{v:.0f}%"


def _num(v) -> str:
    from app.services.charts import fmt_num
    return fmt_num(v)


def _period_totals(db: Session, client: Client, start: date, end: date, fetch: bool, transport=None) -> dict[int, dict]:
    out = {}
    for acc in an.client_accounts(db, client):
        stored = stored_period_totals(db, acc, start, end)
        if not stored and fetch and not acc.is_demo:
            stored = fetch_period_totals(db, acc, start, end, transport=transport)
        elif not stored and fetch and acc.is_demo:
            stored = fetch_period_totals(db, acc, start, end, transport=_demo_transport())
        out[acc.id] = stored
    return out


def _demo_transport():
    from app.meta.simulator import GraphSimulator
    return GraphSimulator.shared().transport()


def _upsert_report(db: Session, client: Client | None, kind: str, start: date, end: date) -> Report:
    q = select(Report).where(Report.kind == kind, Report.period_start == start, Report.period_end == end)
    q = q.where(Report.client_id == (client.id if client else None)) if client else q.where(Report.client_id.is_(None))
    rep = db.scalar(q)
    if rep and rep.status in ("approved", "sent"):
        return rep  # mai sovrascrivere un report già approvato/inviato
    if rep is None:
        rep = Report(client_id=client.id if client else None, kind=kind, period_start=start, period_end=end)
        db.add(rep)
    return rep


def _facts_json(data: dict) -> str:
    def default(o):
        if isinstance(o, (date, datetime)):
            return o.isoformat()
        return str(o)
    slim = json.loads(json.dumps(data, default=default))
    for k in ("charts",):
        slim.pop(k, None)
    return json.dumps(slim, ensure_ascii=False, default=default)[:120_000]


# ======================================================================= schemi AI
ObjectiveKey = Literal["visibilita", "interazione", "interesse", "visite_profilo", "conversione"]


class ContentIdea(BaseModel):
    titolo: str
    formato: Literal["Reel", "Carosello", "Post statico", "Storia"]
    hook: str = Field(description="Prima frase/primi secondi")
    descrizione: str
    obiettivo: ObjectiveKey
    motivazione: str = Field(description="Perché ha senso per questo cliente, con riferimento ai dati forniti")


class ContentComment(BaseModel):
    media_id: int
    commento: str


class WeeklyNarrative(BaseModel):
    sintesi: str
    commenti_contenuti: list[ContentComment]
    perche_hanno_funzionato: list[str]
    perche_hanno_funzionato_meno: list[str]
    argomenti_da_riprendere: list[str]
    format_da_replicare: list[str] = Field(description="Almeno 2")
    contenuti_da_modificare: list[str]
    nuove_idee_da_testare: list[str]
    idee_contenuto: list[ContentIdea] = Field(description="Almeno 3 idee concrete")
    suggerimento_strategia: str


class ClientDigest(BaseModel):
    client_id: int
    priorita: Literal["alta", "media", "bassa"]
    commento: str
    azioni: list[str]


class DailyNarrative(BaseModel):
    sintesi: str
    clienti: list[ClientDigest]


class MonthlyClientNarrative(BaseModel):
    sintesi: str = Field(description="Sintesi del mese comprensibile a un non esperto")
    crescita_account: str
    visualizzazioni: str
    copertura: str
    interazioni: str
    follower: str
    visite_profilo: str
    analisi_contenuti: str
    top_contenuti: str
    format_migliori: str
    confronto_mese_precedente: str
    risultati_raggiunti: list[str]
    opportunita_miglioramento: list[str]
    suggerimenti_mese_successivo: list[str]


class MonthlyInternalNarrative(BaseModel):
    sintesi_strategica: str
    cosa_funziona: list[str]
    cosa_non_funziona: list[str]
    ruoli_dei_contenuti: list[str] = Field(description="Quali contenuti servono visibilità, interazione, interesse, profilo, conversione")
    frequenza_e_timing: str
    rischi_e_segnali: list[str]
    test_proposti: list[str]


class Topic(BaseModel):
    titolo: str
    motivazione: str


class Rubrica(BaseModel):
    nome: str
    descrizione: str
    formato: Literal["Reel", "Carosello", "Post statico", "Storia"]
    frequenza: str
    obiettivo: ObjectiveKey


class Distribuzione(BaseModel):
    reel_pct: int
    caroselli_pct: int
    post_pct: int
    post_totali_mese: int
    storie_settimanali: int
    motivazione: str


class Remake(BaseModel):
    media_id: int
    perche: str
    nuova_versione: str


class PEDNarrative(BaseModel):
    sintesi: str
    argomenti_da_riprendere: list[Topic]
    format_da_mantenere: list[Topic]
    format_da_ridurre: list[Topic]
    rubriche_da_testare: list[Rubrica]
    contenuti_da_eliminare_o_ripensare: list[Topic]
    distribuzione: Distribuzione
    idee_contenuto: list[ContentIdea]
    hook_suggeriti: list[str]
    cta_suggerite: list[str]
    contenuti_da_riproporre: list[Remake]
    settimana_tipo: list[str] = Field(description="Esempio di settimana editoriale, un elemento per giorno di pubblicazione")


def _ai_or_none(schema, system: str, client: Client | None, facts: dict, instructions: str, effort: str = "high"):
    if not get_settings().ai_available:
        return None
    profile = _client_profile_text(client) if client else f"AGENZIA: {get_settings().agency_name}"
    content = [{"type": "text", "text": f"{profile}\n\nDEFINIZIONI METRICHE:\n{an.__doc__}\n\nDATI (JSON, unica fonte di numeri ammessa):\n{_facts_json(facts)}\n\nCOMPITO:\n{instructions}"}]
    try:
        return ai.generate(schema, system, content, effort=effort)
    except ai.AIUnavailable as e:
        log.warning("Narrativa AI non disponibile, uso regole: %s", e)
        return None


SYSTEM_STRATEGIST = ("Sei il Senior Social Media Analyst e Content Strategist interno dell'agenzia "
                     f"{get_settings().agency_name}. Interpreti i dati Instagram dei clienti per prendere decisioni editoriali migliori.")


# ======================================================================= contenuti di un periodo
def _scored(db: Session, client: Client, start_utc: datetime, end_utc: datetime, base: an.Baseline):
    media = an.client_media(db, client, start_utc, end_utc)
    return [an.score_content(m, base) for m in media]


def _rankings(scores: list[an.ContentScore]) -> dict[str, Any]:
    valid = [s for s in scores if s.composite is not None]
    by = sorted(valid, key=lambda s: -s.composite)
    reels = [s for s in by if s.media.format == "REEL"]
    carousels = [s for s in by if s.media.format == "CAROUSEL"]
    topics = an.group_performance(valid, "topic") if valid else []
    for t in topics:
        t["composite"] = an._r(an.safe_median(s.composite for s in valid if s.media.tags and s.media.tags.topic == t["value"]), 0)
    topics.sort(key=lambda t: -(t["composite"] or 0))
    formats = an.group_performance(valid, "format") if valid else []
    for f in formats:
        f["composite"] = an._r(an.safe_median(s.composite for s in valid if FORMAT_LABELS.get(s.media.format) == f["value"]), 0)
    formats.sort(key=lambda f: -(f["composite"] or 0))
    return {
        "top3": [s.media.id for s in by[:3]],
        "bottom3": [s.media.id for s in by[-3:][::-1]] if len(by) > 3 else [],
        "best_reel": reels[0].media.id if reels else None,
        "best_carousel": carousels[0].media.id if carousels else None,
        "best_topic": topics[0] if topics else None,
        "best_format": formats[0] if formats else None,
        "topics": topics,
        "formats": formats,
    }


# ======================================================================= DAILY
def build_daily_digest(db: Session, day: date) -> Report:
    """Riepilogo operativo: per ogni cliente, ieri vs mediana 7 giorni, contenuti nuovi, anomalie, opportunità."""
    clients = list(db.scalars(select(Client).where(Client.active.is_(True)).order_by(Client.name)).all())
    data: dict[str, Any] = {"day": day.isoformat(), "clients": []}
    for c in clients:
        data["clients"].append(_daily_client_facts(db, c, day))
    rep = _upsert_report(db, None, "daily_digest", day, day)
    rep.title = f"Riepilogo operativo {day.strftime('%d/%m/%Y')}"
    rep.status = "internal"
    rep.data = data
    narr = _ai_or_none(DailyNarrative, SYSTEM_STRATEGIST, None, data,
                       "Scrivi il riepilogo operativo di oggi per il team. Parti dai contenuti pubblicati IERI (posts_yesterday): come stanno andando "
                       "rispetto ai precedenti dello stesso formato. Poi una sintesi generale (3-5 frasi) e, per ogni cliente, "
                       "un commento interpretativo breve (come farebbe un analista: cosa è successo e perché è rilevante), "
                       "una priorità e 1-3 azioni operative concrete. Commenta i contenuti nuovi confrontandoli con i precedenti "
                       "dello stesso formato usando i delta forniti (es. 'copertura +35% rispetto alla mediana degli ultimi 10 Reel').",
                       effort="medium")
    if narr:
        rep.narrative, rep.narrative_source = narr.model_dump(), "ai"
    else:
        rep.narrative, rep.narrative_source = _daily_rules(data), "rules"
    db.flush()
    return rep


def local_yesterday() -> date:
    """Ieri secondo il calendario italiano (non quello di Meta, che chiude la giornata alle 9:00 italiane)."""
    return datetime.now(ZoneInfo(get_settings().timezone)).date() - timedelta(days=1)


def posts_of_day(db: Session, c: Client, day: date) -> list[dict]:
    """Contenuti pubblicati nel giorno `day` (ora italiana) con i risultati attuali e il confronto con i precedenti."""
    s_utc, e_utc = local_range_to_utc(day, day)
    now = an.utcnow()
    peers = an.client_media(db, c, now - timedelta(days=120))
    out = []
    for m in an.client_media(db, c, s_utc, e_utc, include_stories=True):
        comps = {met: an.compare_recent_post(m, peers, met) for met in ("reach", "views", "saved", "shares")}
        local = m.timestamp.replace(tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo(get_settings().timezone))
        out.append({"media_id": m.id, "format": FORMAT_LABELS.get(m.format, m.format), "permalink": m.permalink,
                    "published": local.strftime("%Y-%m-%d %H:%M"), "thumbnail": m.thumbnail_path,
                    "caption_excerpt": (m.caption or "")[:120], "topic": m.tags.topic if m.tags else "",
                    "views": m.views, "reach": m.reach, "likes": an.m_likes(m), "comments": an.m_comments(m),
                    "saved": m.saved, "shares": m.shares, "interactions": an.m_interactions(m),
                    "er_reach": an._r(an.er_reach(m)), "age_hours": round((now - m.timestamp).total_seconds() / 3600, 1),
                    "updated": m.insights_updated_at.strftime("%d/%m %H:%M") if m.insights_updated_at else None,
                    "comparisons": {k: ({**v, "delta_pct": round(v["delta_pct"], 1)} if v else None) for k, v in comps.items()}})
    return sorted(out, key=lambda x: x["published"])


def _daily_client_facts(db: Session, c: Client, day: date) -> dict:
    accs = an.client_accounts(db, c)
    from app.services.sync import meta_today
    acct_day = min(day, meta_today() - timedelta(days=1))  # ultima giornata Meta completa
    y = an.period_summary(db, c, acct_day, acct_day)
    hist = [an.period_summary(db, c, acct_day - timedelta(days=i), acct_day - timedelta(days=i)) for i in range(1, 8)]
    ref = {k: an.safe_median(h.get(k) for h in hist) for k in ["views", "reach", "total_interactions", "profile_views", "new_followers"]}
    now = an.utcnow()
    peers = an.client_media(db, c, now - timedelta(days=120))
    new_posts = []
    for m in [p for p in peers if p.timestamp >= now - timedelta(hours=72)]:
        comps = {met: an.compare_recent_post(m, peers, met) for met in ("reach", "views", "saved", "shares")}
        new_posts.append({"media_id": m.id, "format": FORMAT_LABELS.get(m.format, m.format),
                          "published": m.timestamp.strftime("%Y-%m-%d %H:%M"),
                          "caption_excerpt": (m.caption or "")[:120], "topic": m.tags.topic if m.tags else "",
                          "reach": m.reach, "views": m.views, "er_reach": an._r(an.er_reach(m)),
                          "comparisons": {k: ({**v, "delta_pct": round(v["delta_pct"], 1)} if v else None) for k, v in comps.items()}})
    base = an.baseline_for(db, c, now, 90)
    recent = [an.score_content(m, base) for m in peers if now - timedelta(days=14) <= m.timestamp <= now - timedelta(hours=48)]
    outp = [s.as_dict() for s in recent if s.composite and s.composite >= 125]
    underp = [s.as_dict() for s in recent if s.composite and s.composite <= 70]
    formats14 = an.group_performance(recent, "format") if recent else []
    return {
        "client_id": c.id, "client": c.name,
        "accounts": [{"username": a.username, "status": a.status, "last_synced_at": a.last_synced_at.isoformat() if a.last_synced_at else None,
                      "followers": a.followers_count} for a in accs],
        "yesterday": {k: y.get(k) for k in ["views", "reach", "total_interactions", "likes", "comments", "saves", "shares",
                                            "profile_views", "new_followers", "follows", "unfollows", "net_followers", "er_reach"]},
        "account_day": acct_day.isoformat(),
        "posts_yesterday": posts_of_day(db, c, day),
        "median_prev_7d": ref,
        "delta_vs_7d": {k: an._r(an.pct_change(y.get(k), ref[k]), 1) for k in ref},
        "new_posts": new_posts,
        "outperformers": outp[:3],
        "underperformers": underp[:3],
        "anomalies": an.detect_anomalies(db, c, acct_day),
        "formats_14d": formats14,
    }


def _daily_rules(data: dict) -> dict:
    out = {"sintesi": "", "clienti": []}
    n_anom = 0
    for cf in data["clients"]:
        lines, actions = [], []
        py = cf.get("posts_yesterday", [])
        if py:
            lines.append(f"Ieri pubblicati {len(py)} contenuti.")
        else:
            lines.append("Ieri nessun contenuto pubblicato.")
        d = cf["delta_vs_7d"]
        if d.get("reach") is not None:
            lines.append(f"Ieri copertura {_num(cf['yesterday']['reach'])} ({_p(d['reach'])} rispetto alla mediana dei 7 giorni precedenti), "
                         f"visualizzazioni {_num(cf['yesterday']['views'])} ({_p(d.get('views'))}).")
        for p in cf["new_posts"]:
            comp = p["comparisons"].get("reach")
            if comp and comp["n_peers"] >= 3:
                verb = "superiore" if comp["delta_pct"] >= 0 else "inferiore"
                s = (f"Il {p['format']} del {p['published'][:10]} ha una copertura {verb} del {abs(comp['delta_pct']):.0f}% rispetto alla "
                     f"mediana degli ultimi {comp['n_peers']} {PLURALS.get(p['format'], p['format'])} ({comp['method']}, {comp['age_hours']:.0f}h dalla pubblicazione).")
                sv = p["comparisons"].get("saved")
                if comp["delta_pct"] >= 25:
                    s += f" Il tema{(' «' + p['topic'] + '»') if p['topic'] else ''} sembra aver generato interesse: valutare di svilupparlo nuovamente."
                    if sv and sv["delta_pct"] >= 25:
                        s += f" Anche i salvataggi sono sopra la norma ({_p(sv['delta_pct'])})."
                    actions.append("Rispondere ai commenti e valutare una storia di rilancio del contenuto in crescita.")
                elif comp["delta_pct"] <= -30:
                    s += " Partenza debole: verificare hook, copertina e orario di pubblicazione."
                lines.append(s)
        for a in cf["anomalies"]:
            n_anom += 1
            lines.append(f"Variazione anomala su @{a['account']}: {a['label']} {_p(a['delta_pct'])} rispetto alla norma del periodo.")
            if a["direction"] == "down":
                actions.append(f"Verificare il calo di {a['label']} su @{a['account']}.")
        for o in cf["outperformers"][:2]:
            lines.append(f"In evidenza: {o['format_label']} del {o['date'][:10]} (indice {o['composite']}, punti di forza: {', '.join(o['strengths']) or 'equilibrato'}).")
        for acc in cf["accounts"]:
            if acc["status"] != "connected":
                actions.append(f"@{acc['username']}: collegamento da ripristinare ({acc['status']}).")
        prio = "alta" if any(a["direction"] == "down" for a in cf["anomalies"]) or any(x["status"] != "connected" for x in cf["accounts"]) \
            else "media" if cf["new_posts"] or cf["anomalies"] else "bassa"
        out["clienti"].append({"client_id": cf["client_id"], "priorita": prio,
                               "commento": " ".join(lines) or "Nessuna variazione rilevante rispetto ai giorni precedenti.",
                               "azioni": actions[:3]})
    out["sintesi"] = (f"{len(data['clients'])} clienti monitorati, {n_anom} variazioni anomale rilevate. "
                      "Le priorità alte richiedono una verifica oggi.")
    return out


# ======================================================================= WEEKLY
def build_weekly(db: Session, client: Client, week_start: date, fetch: bool = True, transport=None) -> Report:
    week_end = week_start + timedelta(days=6)
    prev_start, prev_end = week_start - timedelta(days=7), week_start - timedelta(days=1)
    cur = an.period_summary(db, client, week_start, week_end, _period_totals(db, client, week_start, week_end, fetch, transport))
    prev = an.period_summary(db, client, prev_start, prev_end, _period_totals(db, client, prev_start, prev_end, fetch, transport))
    s_utc, e_utc = local_range_to_utc(week_start, week_end)
    base = an.baseline_for(db, client, s_utc, 90)
    if base.n < 5:  # cliente nuovo: baseline anche sui contenuti della settimana
        base = an.build_baseline(an.client_media(db, client, s_utc - timedelta(days=90), e_utc))
    scores = _scored(db, client, s_utc, e_utc, base)
    hist_scores = [an.score_content(m, base) for m in an.client_media(db, client, e_utc - timedelta(days=120), e_utc)]
    patterns = [p.as_dict() for p in an.learn_patterns(hist_scores)[:15]]
    data = {
        "client": client.name, "period": {"start": week_start.isoformat(), "end": week_end.isoformat()},
        "summary": cur, "previous": {k: v for k, v in prev.items() if k != "series"},
        "deltas": {k: an._r(v, 1) for k, v in an.compare_summaries(cur, prev).items()},
        "contents": [s.as_dict() for s in scores],
        "rankings": _rankings(scores),
        "baseline": {"n": base.n, "overall": {k: an._r(v) for k, v in base.overall.items()}},
        "patterns_120d": patterns,
        "format_mix": an.format_mix([s.media for s in scores]),
    }
    rep = _upsert_report(db, client, "weekly", week_start, week_end)
    if rep.status in ("approved", "sent"):
        return rep
    rep.title = f"Report settimanale {client.name} · {week_start:%d/%m}–{week_end:%d/%m/%Y}"
    rep.status = "internal"
    rep.data = data
    narr = _ai_or_none(WeeklyNarrative, SYSTEM_STRATEGIST, client, data,
                       "Prepara l'analisi strategica settimanale interna (sezioni D ed E). Per ogni contenuto della settimana scrivi un "
                       "commento interpretativo (commenti_contenuti, usa media_id). Spiega perché alcuni contenuti hanno funzionato e altri meno "
                       "(con riferimento a formato, argomento, hook, stile, CTA, orario e agli indici per obiettivo), quali argomenti riprendere, "
                       "quali format replicare (almeno 2), cosa modificare, cosa testare. Proponi almeno 3 idee di contenuto concrete e "
                       "1 suggerimento per migliorare la strategia. Usa i pattern storici (patterns_120d) solo con la loro confidenza.")
    if narr:
        rep.narrative, rep.narrative_source = narr.model_dump(), "ai"
    else:
        rep.narrative, rep.narrative_source = _weekly_rules(data), "rules"
    db.flush()
    return rep


def _content_label(c: dict) -> str:
    cap = (c.get("caption_excerpt") or "").split("\n")[0][:60]
    return f"{c['format_label']} del {c['date'][:10]}" + (f" «{cap}»" if cap else "")


def _traits(c: dict) -> str:
    bits = [f"argomento {c['topic']}" if c.get("topic") else "", f"hook {c['hook_type']}" if c.get("hook_type") else "",
            c.get("communication_style") or "", f"CTA {c['cta_type']}" if c.get("cta_type") and c["cta_type"] != "nessuna" else ""]
    return ", ".join(b for b in bits if b)


def _weekly_rules(data: dict) -> dict:
    contents = {c["media_id"]: c for c in data["contents"]}
    rk = data["rankings"]
    pats = data["patterns_120d"]
    pos = [p for p in pats if p["lift_pct"] > 0]
    neg = [p for p in pats if p["lift_pct"] < 0]
    d = data["deltas"]
    sint = (f"Settimana con {len(contents)} contenuti pubblicati. Visualizzazioni {_p(d.get('views'))}, copertura {_p(d.get('reach'))}, "
            f"interazioni {_p(d.get('total_interactions'))} e visite al profilo {_p(d.get('profile_views'))} rispetto alla settimana precedente.")
    comments = []
    for c in contents.values():
        if c["composite"] is None:
            comments.append({"media_id": c["media_id"], "commento": "Metriche non ancora disponibili."})
            continue
        st = ", ".join(c["strengths"]) or "nessun obiettivo sopra la norma"
        wk = ", ".join(c["weaknesses"])
        comments.append({"media_id": c["media_id"], "commento":
                         f"Indice complessivo {c['composite']} (100 = norma del cliente per questo formato). Punti di forza: {st}."
                         + (f" Sotto la norma: {wk}." if wk else "")})
    good = []
    for mid in rk["top3"]:
        c = contents[mid]
        t = _traits(c)
        match = [p for p in pos if p["value"] in (c.get("topic"), c.get("hook_type"), c.get("communication_style"), c.get("format_label"), c.get("intent"))]
        st = f"forte su {', '.join(c['strengths'])}" if c["strengths"] else "risultato equilibrato, senza picchi su un singolo obiettivo"
        s = f"{_content_label(c)}: indice {c['composite']}, {st}" + (f" ({t})" if t else "") + "."
        if match:
            s += f" Coerente con un pattern storico: {match[0]['sentence']}"
        good.append(s)
    bad = []
    for mid in rk["bottom3"]:
        c = contents[mid]
        wk = f"debole su {', '.join(c['weaknesses'])}" if c["weaknesses"] else "leggermente sotto la norma, senza cali marcati su un singolo obiettivo"
        s = f"{_content_label(c)}: indice {c['composite']}, {wk}."
        match = [p for p in neg if p["value"] in (c.get("topic"), c.get("hook_type"), c.get("communication_style"), c.get("format_label"), c.get("intent"))]
        if match:
            s += f" Storicamente: {match[0]['sentence']}"
        bad.append(s)
    topics = [f"{t['value']} (indice mediano {t['composite']}, n={t['n']})" for t in rk["topics"][:3] if (t.get("composite") or 0) >= 100]
    fmts = [p["sentence"] for p in pos if p["dimension"] in ("format", "communication_style", "hook_type", "intent")][:2]
    if len(fmts) < 2:
        fmts += [f"{f['value']} (indice mediano {f['composite']}, n={f['n']})" for f in rk["formats"][:2 - len(fmts)]]
    fixes = []
    advice = {"Visibilità": "rivedere hook dei primi 2 secondi e copertina", "Interesse": "aggiungere contenuto utile da salvare (checklist, passaggi, dati)",
              "Interazione": "chiudere con una domanda specifica o un invito al confronto", "Conversione (proxy)": "inserire una CTA esplicita verso profilo o link",
              "Visite al profilo": "creare curiosità sul profilo (serie, 'parte 2', rimando a contenuti fissati)"}
    for mid in rk["bottom3"]:
        c = contents[mid]
        tips = [advice[w] for w in c["weaknesses"] if w in advice]
        if tips:
            fixes.append(f"{_content_label(c)}: {'; '.join(tips[:2])}.")
    best_topic = (rk.get("best_topic") or {}).get("value") or "l'argomento più performante"
    best_fmt = (rk.get("best_format") or {}).get("value") or "Reel"
    best_hook = next((p["value"] for p in pos if p["dimension"] == "hook_type"), "domanda")
    ideas = [
        {"titolo": f"Nuova puntata su «{best_topic}»", "formato": best_fmt if best_fmt in ("Reel", "Carosello", "Post statico") else "Reel",
         "hook": f"Hook di tipo {best_hook}", "descrizione": "Riprendere il tema con un angolo nuovo (errore comune, caso reale o domanda dei follower).",
         "obiettivo": "visibilita", "motivazione": "Argomento con l'indice più alto della settimana."},
        {"titolo": f"Carosello salvabile su «{best_topic}»", "formato": "Carosello", "hook": "Promessa concreta nella prima slide",
         "descrizione": "Guida in 5-7 slide con passaggi pratici e slide finale riassuntiva.", "obiettivo": "interesse",
         "motivazione": "I caroselli informativi tendono a servire l'obiettivo interesse (salvataggi): verificare con i dati del cliente."},
        {"titolo": "Contenuto di conversione con CTA esplicita", "formato": "Reel", "hook": "Problema del target in prima persona",
         "descrizione": "Mostrare il servizio/prodotto come soluzione e chiudere con CTA a link in bio o DM.", "obiettivo": "conversione",
         "motivazione": "Testare quali CTA generano follow e click al link."},
    ]
    mix = data.get("format_mix") or {}
    strategy = (f"Mix della settimana: Reel {mix.get('REEL', 0):.0f}%, caroselli {mix.get('CAROUSEL', 0):.0f}%, post {mix.get('IMAGE', 0):.0f}%. "
                f"Allineare la programmazione ai format con indice mediano più alto ({best_fmt}) senza eliminare quelli che servono interesse e conversione.")
    return {"sintesi": sint, "commenti_contenuti": comments, "perche_hanno_funzionato": good, "perche_hanno_funzionato_meno": bad,
            "argomenti_da_riprendere": topics or ["Dati insufficienti per individuare un argomento dominante questa settimana."],
            "format_da_replicare": fmts, "contenuti_da_modificare": fixes,
            "nuove_idee_da_testare": [p["sentence"] for p in pats if p["confidence"] == "indicativa"][:3] or
                                     ["Testare due hook diversi sullo stesso argomento a distanza di una settimana (A/B sequenziale)."],
            "idee_contenuto": ideas, "suggerimento_strategia": strategy}


# ======================================================================= MONTHLY CLIENT
def build_monthly_client(db: Session, client: Client, month_start: date, fetch: bool = True, transport=None) -> Report:
    start, end = month_bounds(month_start)
    pstart, pend = month_bounds(start - timedelta(days=1))
    cur = an.period_summary(db, client, start, end, _period_totals(db, client, start, end, fetch, transport))
    prev = an.period_summary(db, client, pstart, pend, _period_totals(db, client, pstart, pend, fetch, transport))
    s_utc, e_utc = local_range_to_utc(start, end)
    base = an.build_baseline(an.client_media(db, client, s_utc - timedelta(days=90), e_utc))
    scores = _scored(db, client, s_utc, e_utc, base)
    ps, pe = local_range_to_utc(pstart, pend)
    prev_media = an.client_media(db, client, ps, pe)
    rk = _rankings(scores)
    top5 = sorted([s for s in scores if s.composite], key=lambda s: -s.composite)[:5]
    data = {
        "client": client.name, "month": month_label(start), "prev_month": month_label(pstart),
        "period": {"start": start.isoformat(), "end": end.isoformat()},
        "summary": cur, "previous": {k: v for k, v in prev.items() if k != "series"},
        "deltas": {k: an._r(v, 1) for k, v in an.compare_summaries(cur, prev).items()},
        "posts_count": len(scores), "prev_posts_count": len(prev_media),
        "contents": [s.as_dict() for s in scores],
        "top_contents": [s.as_dict() for s in top5],
        "formats": rk["formats"], "topics": rk["topics"][:6],
        "format_chart_items": [[f"{f['value']} ({f['n']})", f["reach_median"]] for f in rk["formats"]],
        "format_mix": an.format_mix([s.media for s in scores]),
    }
    rep = _upsert_report(db, client, "monthly_client", start, end)
    if rep.status in ("approved", "sent"):
        return rep
    rep.title = f"Report {month_label(start)} · {client.name}"
    rep.status = "draft"  # i report per i clienti richiedono SEMPRE approvazione
    rep.data = data
    narr = _ai_or_none(MonthlyClientNarrative,
                       SYSTEM_STRATEGIST + " Ora scrivi per il CLIENTE finale: linguaggio semplice, spiega cosa significano le metriche, "
                       "valorizza il lavoro svolto senza esagerare e senza inventare.", client, data,
                       "Scrivi i testi del report mensile per il cliente, sezione per sezione. Ogni testo 2-4 frasi, comprensibile a chi non "
                       "conosce il marketing digitale (es. 'copertura = persone diverse raggiunte'). Confronta con il mese precedente usando i delta. "
                       "Risultati raggiunti: solo miglioramenti reali presenti nei dati. Opportunità: onesta ma costruttiva. "
                       "Suggerimenti per il mese successivo: 3-5, concreti e specifici per il cliente.")
    if narr:
        rep.narrative, rep.narrative_source = narr.model_dump(), "ai"
    else:
        rep.narrative, rep.narrative_source = _monthly_client_rules(data), "rules"
    db.flush()
    return rep


def _monthly_client_rules(data: dict) -> dict:
    s, d = data["summary"], data["deltas"]
    def trend(k):
        v = d.get(k)
        if v is None:
            return "non confrontabile con il mese precedente"
        return f"in crescita del {v:.0f}%" if v > 2 else f"in calo del {abs(v):.0f}%" if v < -2 else "stabile"
    res = []
    for k, label in [("views", "Visualizzazioni"), ("reach", "Persone raggiunte"), ("total_interactions", "Interazioni"),
                     ("profile_views", "Visite al profilo"), ("new_followers", "Nuovi follower")]:
        if d.get(k) is not None and d[k] > 2:
            res.append(f"{label}: +{d[k]:.0f}% rispetto a {data['prev_month']}.")
    opp = []
    for k, label in [("reach", "la copertura"), ("total_interactions", "le interazioni"), ("profile_views", "le visite al profilo")]:
        if d.get(k) is not None and d[k] < -2:
            opp.append(f"Recuperare {label} ({d[k]:.0f}% sul mese precedente) lavorando su hook e formati più performanti.")
    best_fmt = (data["formats"][0]["value"] if data["formats"] else None)
    top = data["top_contents"][0] if data["top_contents"] else None
    return {
        "sintesi": f"Nel mese di {data['month']} sono stati pubblicati {data['posts_count']} contenuti. "
                   f"Visualizzazioni: {_num(s.get('views'))} ({trend('views')}); persone raggiunte: {_num(s.get('reach'))} ({trend('reach')}).",
        "crescita_account": f"Il profilo ha chiuso il mese con {_num(s.get('followers_end'))} follower "
                            f"({'+' if (s.get('net_followers') or 0) >= 0 else ''}{_num(s.get('net_followers'))} nel mese).",
        "visualizzazioni": f"Le visualizzazioni indicano quante volte i contenuti sono stati visti: {_num(s.get('views'))}, {trend('views')}.",
        "copertura": f"La copertura indica quante persone diverse hanno visto i contenuti: {_num(s.get('reach'))}, {trend('reach')}."
                     + ("" if s.get("reach_is_deduplicated") else " (Valore calcolato come somma giornaliera.)"),
        "interazioni": f"Like, commenti, salvataggi e condivisioni: {_num(s.get('total_interactions'))} in totale, {trend('total_interactions')}.",
        "follower": f"Nuovi follower nel mese: {_num(s.get('new_followers'))}; crescita netta {_num(s.get('net_followers'))}.",
        "visite_profilo": f"Persone che hanno visitato il profilo: {_num(s.get('profile_views'))}, {trend('profile_views')}.",
        "analisi_contenuti": f"Abbiamo analizzato ogni contenuto confrontandolo con la media del profilo." + (f" Il formato più efficace del mese è stato: {best_fmt}." if best_fmt else ""),
        "top_contenuti": f"Il contenuto con il miglior risultato complessivo è stato il {top['format_label']} del {top['date'][:10]}." if top else "Nessun contenuto nel periodo.",
        "format_migliori": "I diversi formati svolgono funzioni diverse: alcuni fanno conoscere il profilo, altri creano relazione o vengono salvati per il loro valore.",
        "confronto_mese_precedente": f"Rispetto a {data['prev_month']}: visualizzazioni {_p(d.get('views'))}, copertura {_p(d.get('reach'))}, interazioni {_p(d.get('total_interactions'))}.",
        "risultati_raggiunti": res or ["Il profilo ha mantenuto una presenza costante nel mese."],
        "opportunita_miglioramento": opp or ["Consolidare i formati che hanno funzionato meglio aumentando la costanza di pubblicazione."],
        "suggerimenti_mese_successivo": [f"Dare più spazio al formato {best_fmt}." if best_fmt else "Mantenere la costanza di pubblicazione.",
                                         "Riprendere gli argomenti dei contenuti migliori con un nuovo punto di vista.",
                                         "Inserire inviti all'azione chiari (salva, condividi, scrivici)."],
    }


# ======================================================================= MONTHLY INTERNAL + PED
def _strategy_facts(db: Session, client: Client, start: date, end: date) -> dict:
    s_utc, e_utc = local_range_to_utc(start, end)
    hist = an.client_media(db, client, e_utc - timedelta(days=150), e_utc)
    base = an.build_baseline(hist)
    scores = [an.score_content(m, base) for m in hist]
    month_scores = [s for s in scores if s.media.timestamp >= s_utc]
    dims = {k: an.group_performance(scores, k) for k in an.DIMENSIONS}
    patterns = [p.as_dict() for p in an.learn_patterns(scores)[:25]]
    remake = sorted([s for s in scores if s.composite and s.composite >= 130 and s.media.timestamp < e_utc - timedelta(days=21)],
                    key=lambda s: -s.composite)[:6]
    return {
        "client": client.name, "month": month_label(start), "next_month": month_label(end + timedelta(days=1)),
        "summary_month": {k: v for k, v in an.period_summary(db, client, start, end).items() if k != "series"},
        "n_contents_150d": len(scores), "n_contents_month": len(month_scores),
        "baseline_150d": {k: an._r(v) for k, v in base.overall.items()},
        "by_dimension": dims, "patterns": patterns,
        "content_roles": an.content_roles(scores),
        "posting_frequency": an.posting_frequency(hist, 8, e_utc),
        "format_mix_month": an.format_mix([s.media for s in month_scores]),
        "remake_candidates": [s.as_dict() for s in remake],
        "weak_contents_month": [s.as_dict() for s in sorted([s for s in month_scores if s.composite], key=lambda s: s.composite)[:4]],
        "top_contents_month": [s.as_dict() for s in sorted([s for s in month_scores if s.composite], key=lambda s: -s.composite)[:5]],
    }


def build_monthly_internal(db: Session, client: Client, month_start: date) -> Report:
    start, end = month_bounds(month_start)
    data = _strategy_facts(db, client, start, end)
    rep = _upsert_report(db, client, "monthly_internal", start, end)
    rep.title = f"Analisi strategica interna {month_label(start)} · {client.name}"
    rep.status = "internal"
    rep.data = data
    narr = _ai_or_none(MonthlyInternalNarrative, SYSTEM_STRATEGIST, client, data,
                       "Analisi strategica interna approfondita: cosa funziona e cosa no per questo cliente (per obiettivo, non solo views), "
                       "il ruolo di ciascun tipo di contenuto (visibilità, interazione, interesse, visite profilo, conversione), frequenza e timing, "
                       "rischi/segnali deboli e test da proporre. Basati su by_dimension, patterns (rispetta la confidenza) e content_roles.")
    rep.narrative, rep.narrative_source = (narr.model_dump(), "ai") if narr else (_internal_rules(data), "rules")
    db.flush()
    return rep


def _internal_rules(data: dict) -> dict:
    pats = data["patterns"]
    pos = [p["sentence"] for p in pats if p["lift_pct"] > 0][:6]
    neg = [p["sentence"] for p in pats if p["lift_pct"] < 0][:6]
    roles = []
    for k, items in data["content_roles"].items():
        if items:
            fm = {}
            for it in items:
                fm[it["format"]] = fm.get(it["format"], 0) + 1
            top_fmt = max(fm, key=fm.get)
            roles.append(f"{an.OBJ_BY_KEY[k].label}: i contenuti migliori sono soprattutto {FORMAT_LABELS.get(top_fmt, top_fmt)} (top 3 per indice).")
    freq = data["posting_frequency"]
    avg = sum(f["posts"] for f in freq) / len(freq) if freq else 0
    days = data["by_dimension"].get("weekday", [])
    best_day = max(days, key=lambda r: r.get("visibilita") or 0)["value"] if days else None
    return {
        "sintesi_strategica": f"Analisi su {data['n_contents_150d']} contenuti degli ultimi 150 giorni ({data['n_contents_month']} nel mese).",
        "cosa_funziona": pos or ["Campione ancora insufficiente per pattern affidabili (servono almeno 3 contenuti per gruppo)."],
        "cosa_non_funziona": neg or ["Nessun pattern negativo significativo."],
        "ruoli_dei_contenuti": roles,
        "frequenza_e_timing": f"Frequenza media {avg:.1f} contenuti/settimana nelle ultime 8 settimane." + (f" Giorno con copertura mediana più alta: {best_day}." if best_day else ""),
        "rischi_e_segnali": [f"Contenuto debole del mese: {_content_label(c)} (indice {c['composite']})." for c in data["weak_contents_month"][:2]],
        "test_proposti": [p["sentence"] + " Da verificare con un test dedicato." for p in pats if p["confidence"] == "indicativa"][:3],
    }


def build_ped(db: Session, client: Client, month_start: date) -> Report:
    start, end = month_bounds(month_start)
    data = _strategy_facts(db, client, start, end)
    nstart, nend = month_bounds(end + timedelta(days=1))
    rep = _upsert_report(db, client, "ped", nstart, nend)
    rep.title = f"Raccomandazioni PED {month_label(nstart)} · {client.name}"
    rep.status = "internal"
    rep.data = data
    narr = _ai_or_none(PEDNarrative, SYSTEM_STRATEGIST, client, data,
                       f"Elabora le raccomandazioni per il piano editoriale (PED) di {month_label(nstart)}: argomenti da riprendere, format da "
                       "mantenere e da ridurre, nuove rubriche da testare (coerenti con pilastri e identità del cliente), contenuti da eliminare o "
                       "ripensare, distribuzione consigliata tra Reel/caroselli/post (somma 100, giustificata dai dati e dal ruolo di ciascun formato), "
                       "almeno 6 idee di contenuto, hook e CTA suggeriti nel tono di voce del cliente, contenuti già vincenti da riproporre in una "
                       "nuova versione (usa media_id da remake_candidates) e una settimana tipo.")
    rep.narrative, rep.narrative_source = (narr.model_dump(), "ai") if narr else (_ped_rules(data, client), "rules")
    db.flush()
    return rep


def _ped_rules(data: dict, client: Client) -> dict:
    fm = data["by_dimension"].get("format", [])
    perf = {r["value"]: r for r in fm}
    mix = data["format_mix_month"] or {"REEL": 50, "CAROUSEL": 30, "IMAGE": 20}
    raw = {}
    for code, label in (("REEL", "Reel"), ("CAROUSEL", "Carosello"), ("IMAGE", "Post statico")):
        r = perf.get(label, {})
        score = an.safe_median([r.get(k) for k in ("visibilita", "interazione", "interesse")]) or 100
        raw[code] = max(10.0, min(70.0, (mix.get(code, 0) or 10) * (score / 100) ** 0.5))
    tot = sum(raw.values())
    dist = {k: int(round(v / tot * 100 / 5) * 5) for k, v in raw.items()}
    dist["REEL"] += 100 - sum(dist.values())
    weekly = sum(f["posts"] for f in data["posting_frequency"]) / max(1, len(data["posting_frequency"]))
    topics = [r for r in data["by_dimension"].get("topic", []) if r["n"] >= 2]
    topics.sort(key=lambda r: -((r.get("visibilita") or 0) + (r.get("interesse") or 0)))
    keep = [r for r in fm if (r.get("visibilita") or 0) >= 100 or (r.get("interesse") or 0) >= 110]
    reduce_ = [r for r in fm if (r.get("visibilita") or 100) < 85 and (r.get("interesse") or 100) < 90 and (r.get("conversione") or 100) < 90]
    pillars = client.content_pillars or []
    hooks = [r["value"] for r in sorted(data["by_dimension"].get("hook_type", []), key=lambda r: -(r.get("visibilita") or 0)) if r["n"] >= 2][:3]
    ctas = [r["value"] for r in sorted(data["by_dimension"].get("cta_type", []), key=lambda r: -(r.get("conversione") or 0)) if r["value"] != "nessuna"][:3]
    return {
        "sintesi": f"Raccomandazioni basate su {data['n_contents_150d']} contenuti degli ultimi 150 giorni.",
        "argomenti_da_riprendere": [{"titolo": t["value"], "motivazione": f"Indice visibilità {t.get('visibilita')}, interesse {t.get('interesse')} (n={t['n']})."} for t in topics[:4]],
        "format_da_mantenere": [{"titolo": r["value"], "motivazione": f"Visibilità {r.get('visibilita')}, interesse {r.get('interesse')} (n={r['n']})."} for r in keep],
        "format_da_ridurre": [{"titolo": r["value"], "motivazione": f"Sotto la norma su visibilità, interesse e conversione (n={r['n']})."} for r in reduce_],
        "rubriche_da_testare": [{"nome": f"Rubrica «{p}»", "descrizione": f"Appuntamento fisso dedicato al pilastro {p}.", "formato": "Reel",
                                 "frequenza": "settimanale", "obiettivo": "visibilita"} for p in pillars[:2]],
        "contenuti_da_eliminare_o_ripensare": [{"titolo": _content_label(c), "motivazione": f"Indice {c['composite']}: debole su {', '.join(c['weaknesses']) or 'più obiettivi'}."} for c in data["weak_contents_month"][:3]],
        "distribuzione": {"reel_pct": dist["REEL"], "caroselli_pct": dist["CAROUSEL"], "post_pct": dist["IMAGE"],
                          "post_totali_mese": int(round(max(weekly, 2) * 4.3)), "storie_settimanali": 10,
                          "motivazione": "Mix attuale ricalibrato in base all'indice mediano di visibilità, interazione e interesse di ciascun formato."},
        "idee_contenuto": _weekly_rules({"contents": [], "rankings": {"top3": [], "bottom3": [], "topics": [], "formats": [],
                                                                       "best_topic": {"value": topics[0]["value"]} if topics else None,
                                                                       "best_format": None},
                                         "patterns_120d": data["patterns"], "deltas": {}, "format_mix": {}})["idee_contenuto"],
        "hook_suggeriti": [f"Hook di tipo «{h}» (storicamente sopra la norma per visibilità)." for h in hooks] or ["Aprire con il problema del target in prima persona."],
        "cta_suggerite": [f"CTA «{c}» (migliore indice conversione)." for c in ctas] or ["Salva questo contenuto per dopo.", "Scrivici in DM per info."],
        "contenuti_da_riproporre": [{"media_id": c["media_id"], "perche": f"Indice {c['composite']}, forte su {', '.join(c['strengths'])}.",
                                     "nuova_versione": "Stesso tema con nuovo hook e formato complementare (es. Reel -> carosello di approfondimento)."}
                                    for c in data["remake_candidates"][:4]],
        "settimana_tipo": [],
    }


# ======================================================================= REPORT CLIENTE (stile slide)
COUNTRIES_IT = {"IT": "Italia", "CH": "Svizzera", "DE": "Germania", "FR": "Francia", "ES": "Spagna", "US": "Stati Uniti", "GB": "Regno Unito",
                "IN": "India", "BR": "Brasile", "ID": "Indonesia", "AT": "Austria", "SM": "San Marino", "RO": "Romania", "AL": "Albania",
                "PL": "Polonia", "NL": "Paesi Bassi", "BE": "Belgio", "PT": "Portogallo", "AR": "Argentina", "MX": "Messico", "TR": "Turchia",
                "EG": "Egitto", "MA": "Marocco", "NG": "Nigeria", "PK": "Pakistan", "PH": "Filippine", "RU": "Russia", "UA": "Ucraina"}


class ClientReportNarrative(BaseModel):
    titolo_sintesi: str = Field(description="Titolo-messaggio della sintesi, es. '17 mila persone raggiunte in dieci settimane'")
    sottotitolo_sintesi: str
    titolo_costanza: str = Field(description="Es. 'In media 3 contenuti a settimana'")
    testo_costanza: str
    titolo_formati: str = Field(description="Es. 'I Reel rendono di più per singolo contenuto'")
    testo_formati: str
    titolo_confronto: str
    sottotitolo_confronto: str
    nota_confronto: str = Field(description="Spiegazione per il cliente del perché dei cambiamenti, senza inventare cause")
    titolo_top: str
    sottotitolo_top: str
    titolo_pubblico: str
    sottotitolo_pubblico: str
    ha_funzionato: list[str] = Field(description="3-5 punti nel formato 'Titolo breve: spiegazione con numeri'")
    dove_crescere: list[str] = Field(description="2-4 punti nel formato 'Titolo breve: spiegazione con numeri'")
    titolo_proposte: str = Field(description="Es. 'Proposte operative per dicembre'")
    proposte: list[str] = Field(description="Esattamente 6 proposte nel formato 'Canale · titolo: perché'")


def _title(m, limit: int = 42) -> str:
    """Titolo leggibile: argomento classificato dall'AI/team, altrimenti la prima riga della didascalia accorciata a parola intera."""
    if m.tags and m.tags.topic and m.tags.source in ("ai", "manual"):
        t = m.tags.topic.strip()
        return t[:1].upper() + t[1:]
    import re
    cap = re.sub(r"[#@]\S+", "", (m.caption or "").strip().split("\n")[0]).strip(" .-–:")
    if not cap:
        return FORMAT_LABELS.get(m.format, m.format)
    if len(cap) <= limit:
        return cap
    cut = cap[:limit].rsplit(" ", 1)[0].rstrip(",;:.")
    return cut + "…"


def _period_label(start: date, end: date) -> str:
    if start.day == 1 and end == month_bounds(start)[1]:
        return month_label(start).capitalize()
    if start.year == end.year:
        return f"{start.day} {MONTHS_IT[start.month - 1]} – {end.day} {MONTHS_IT[end.month - 1]} {end.year}"
    return f"{start.day} {MONTHS_IT[start.month - 1]} {start.year} – {end.day} {MONTHS_IT[end.month - 1]} {end.year}"


def _sum(vals):
    v = [x for x in vals if x is not None]
    return sum(v) if v else None


def build_client_report(db: Session, client: Client, start: date, end: date, fetch: bool = True, transport=None,
                        include_campaigns: bool = False) -> Report:
    days = (end - start).days + 1
    pend = start - timedelta(days=1)
    pstart = pend - timedelta(days=days - 1)
    cur = an.period_summary(db, client, start, end, _period_totals(db, client, start, end, fetch, transport))
    prev = an.period_summary(db, client, pstart, pend, _period_totals(db, client, pstart, pend, fetch, transport))
    s_utc, e_utc = local_range_to_utc(start, end)
    media = an.client_media(db, client, s_utc, e_utc)
    base = an.build_baseline(an.client_media(db, client, s_utc - timedelta(days=90), e_utc))
    scores = [an.score_content(m, base) for m in media]
    reels = [m for m in media if m.format == "REEL"]
    posts = [m for m in media if m.format in ("CAROUSEL", "IMAGE")]

    def avg(ms, fn):
        v = [fn(m) for m in ms if fn(m) is not None]
        return round(sum(v) / len(v)) if v else None

    # settimane (da lunedì)
    wk0 = start - timedelta(days=start.weekday())
    weeks = []
    w = wk0
    tz = ZoneInfo(get_settings().timezone)
    while w <= end:
        ws, we = local_range_to_utc(w, w + timedelta(days=6))
        weeks.append({"label": f"{w.day}/{w.month}", "posts": sum(1 for m in media if ws <= m.timestamp < we)})
        w += timedelta(days=7)
    target = client.weekly_posts_target or 3
    by_month: dict[str, int] = {}
    for m in media:
        lm = m.timestamp.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
        key = MONTHS_IT[lm.month - 1]
        by_month[key] = by_month.get(key, 0) + 1

    def item(m):
        return {"media_id": m.id, "title": _title(m), "format": FORMAT_LABELS.get(m.format, m.format),
                "date": m.timestamp.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz).strftime("%-d/%-m"),
                "permalink": m.permalink, "reach": m.reach, "views": m.views, "comments": an.m_comments(m),
                "likes": an.m_likes(m), "thumbnail": m.thumbnail_path}

    top_reach = [item(m) for m in sorted([m for m in media if m.reach], key=lambda m: -m.reach)[:6]]
    top_comm = [item(m) for m in sorted([m for m in media if an.m_comments(m)], key=lambda m: -(an.m_comments(m) or 0))[:4]]

    # pubblico (primo account con dati)
    audience = None
    for acc in an.client_accounts(db, client):
        if acc.audience:
            a = acc.audience

            def pct(d, limit=None, names=None):
                tot = sum(d.values()) or 1
                items = sorted(d.items(), key=lambda kv: -kv[1])
                if limit:
                    items = items[:limit]
                return [{"label": (names or {}).get(k, k), "code": k, "pct": round(v / tot * 100, 1)} for k, v in items]
            age_order = ["13-17", "18-24", "25-34", "35-44", "45-54", "55-64", "65+"]
            age = a.get("age", {})
            ages = pct(age)
            ages.sort(key=lambda x: age_order.index(x["code"]) if x["code"] in age_order else 99)
            audience = {"country": pct(a.get("country", {}), 5, COUNTRIES_IT), "age": ages,
                        "gender": pct(a.get("gender", {}), names={"F": "Donne", "M": "Uomini", "U": "Non specificato"})}
            break

    reel_views, post_views = _sum(m.views for m in reels), _sum(m.views for m in posts)
    data = {
        "client": client.name, "period_label": _period_label(start, end), "prev_label": _period_label(pstart, pend),
        "period": {"start": start.isoformat(), "end": end.isoformat(), "days": days, "weeks": round(days / 7, 1)},
        "platforms": ["Instagram"],
        "summary": cur, "previous": {k: v for k, v in prev.items() if k != "series"},
        "deltas": {k: an._r(v, 1) for k, v in an.compare_summaries(cur, prev).items()},
        "views_content": _sum([reel_views, post_views]), "reel_views": reel_views, "post_views": post_views,
        "reel_interactions": _sum(an.m_interactions(m) for m in reels), "post_interactions": _sum(an.m_interactions(m) for m in posts),
        "n_reels": len(reels), "n_carousels": sum(1 for m in media if m.format == "CAROUSEL"), "n_images": sum(1 for m in media if m.format == "IMAGE"),
        "posts_count": len(media), "avg_per_week": round(len(media) / max(days / 7, 1), 1),
        "avg_reel_views": avg(reels, lambda m: m.views), "avg_post_views": avg(posts, lambda m: m.views),
        "avg_reel_inter": avg(reels, an.m_interactions), "avg_post_inter": avg(posts, an.m_interactions),
        "weeks": weeks, "weekly_target": target, "weeks_ok": sum(1 for x in weeks if x["posts"] >= target), "by_month": by_month,
        "top_reach": top_reach, "top_comments": top_comm, "audience": audience,
        "contents": [s.as_dict() for s in scores],
        "top_contents": [s.as_dict() for s in sorted([s for s in scores if s.composite], key=lambda s: -s.composite)[:5]],
        "formats": _rankings(scores)["formats"],
    }
    is_month = start.day == 1 and end == month_bounds(start)[1]
    rep = _upsert_report(db, client, "monthly_client", start, end)
    if rep.status in ("approved", "sent"):
        return rep
    rep.title = f"Report social {client.name} · {data['period_label']}"
    rep.status = "draft"
    rep.data = data
    next_label = month_label(end + timedelta(days=1)) if is_month or True else ""
    narr = _ai_or_none(ClientReportNarrative,
                       SYSTEM_STRATEGIST + " Ora scrivi per il CLIENTE finale, in stile presentazione: ogni titolo è un messaggio chiaro "
                       "che riassume il risultato della slide (non un'etichetta), con numeri arrotondati in parole ('17 mila').",
                       client, data,
                       f"Scrivi i testi del report per il periodo {data['period_label']} confrontato con {data['prev_label']}. "
                       "Titoli brevi e concreti, sottotitoli di una o due frasi, linguaggio semplice. 'ha_funzionato' e 'dove_crescere' nel formato "
                       f"'Titolo: spiegazione con numeri'. 6 proposte operative per {next_label} nel formato 'Instagram · Titolo: perché', "
                       "specifiche per il cliente e basate sui contenuti migliori. Nessuna causa inventata.")
    rep.narrative, rep.narrative_source = (narr.model_dump(), "ai") if narr else (_client_report_rules(data, next_label), "rules")
    if include_campaigns:
        data["campaigns_placeholder"] = True
        rep.data = dict(data)
        # campi testuali modificabili dal team prima dell'approvazione ("Modifica i testi")
        rep.narrative = {**rep.narrative, "campagne_titolo": "Campagne pubblicitarie",
                         "campagne_sottotitolo": "Risultati delle campagne Meta Ads del periodo.",
                         "campagne_investimento": "", "campagne_persone_raggiunte": "", "campagne_risultati": "",
                         "campagne_commento": ""}
    db.flush()
    return rep


def _mila(v) -> str:
    if v is None:
        return "n/d"
    if v >= 10_000:
        return f"{round(v / 1000):.0f} mila"
    if v >= 1000:
        return f"{v / 1000:.1f} mila".replace(".", ",").replace(",0 mila", " mila")
    return _num(v)


def _client_report_rules(d: dict, next_label: str) -> dict:
    s, dl = d["summary"], d["deltas"]
    weeks_n = len(d["weeks"])
    reach = s.get("reach")
    rv, pv = d["avg_reel_views"], d["avg_post_views"]
    better_reel = rv is not None and pv is not None and rv >= pv
    diff = round((max(rv, pv) / max(min(rv, pv), 1) - 1) * 100) if rv and pv else None
    top = d["top_reach"][0] if d["top_reach"] else None
    good, grow = [], []
    if d["avg_per_week"] >= d["weekly_target"]:
        good.append(f"Continuità: media di {str(d['avg_per_week']).replace('.', ',')} contenuti a settimana, circa {_mila(d['views_content'])} visualizzazioni su Reel e post.")
    else:
        grow.append(f"Regolarità: {weeks_n - d['weeks_ok']} settimane su {weeks_n} sotto l'obiettivo di {d['weekly_target']} contenuti.")
    if top:
        good.append(f"Contenuto più visto: «{top['title']}» ({top['format']}, {_num(top['reach'])} account raggiunti).")
    for k, label in (("reach", "Persone raggiunte"), ("total_interactions", "Interazioni"), ("profile_views", "Visite al profilo"), ("saves", "Salvataggi")):
        v = dl.get(k)
        if v is not None and v > 3:
            good.append(f"{label}: +{v:.0f}% rispetto a {d['prev_label']}.")
        elif v is not None and v < -3:
            grow.append(f"{label}: {v:.0f}% rispetto a {d['prev_label']}, da recuperare con i formati che hanno funzionato meglio.")
    if d["audience"]:
        it = next((c for c in d["audience"]["country"] if c["code"] == "IT"), None)
        if it and it["pct"] < 60:
            grow.append(f"Pubblico italiano: oggi è il {str(it['pct']).replace('.', ',')}% dei follower, il margine di crescita più importante.")
    best_fmt = "Reel" if better_reel else "caroselli e post"
    proposals = []
    for t in d["top_reach"][:2]:
        proposals.append(f"Instagram · Nuovo contenuto su «{t['title']}»: il tema più visto del periodo, da riprendere con un angolo nuovo.")
    proposals += [f"Instagram · Più {best_fmt}: il formato che in media raggiunge più persone per contenuto.",
                  "Instagram · Carosello di approfondimento: un contenuto da salvare sul tema principale del cliente.",
                  "Instagram · Invito all'azione chiaro: chiudere i contenuti con una domanda o un invito a scrivere.",
                  f"Organizzazione · Calendario approvato in anticipo: per garantire {d['weekly_target']} uscite a settimana."]
    return {
        "titolo_sintesi": f"{_mila(reach)} persone raggiunte" + (f" in {weeks_n} settimane" if weeks_n > 5 else f" a {d['period_label'].lower()}"),
        "sottotitolo_sintesi": f"Con {d['posts_count']} contenuti pubblicati, Reel e post hanno raccolto circa {_mila(d['views_content'])} visualizzazioni "
                               f"e portato {_num(s.get('profile_views'))} visite al profilo.",
        "titolo_costanza": f"In media {str(d['avg_per_week']).replace('.', ',')} contenuti a settimana",
        "testo_costanza": (f"L'obiettivo di {d['weekly_target']} a settimana è stato raggiunto in {d['weeks_ok']} settimane su {weeks_n}."),
        "titolo_formati": ("I Reel rendono di più per singolo contenuto" if better_reel else "Caroselli e post rendono di più per singolo contenuto") if diff is not None else "Visualizzazioni per formato",
        "testo_formati": (f"In media ogni {'Reel' if better_reel else 'post'} raccoglie circa il {diff}% di visualizzazioni in più." if diff is not None else ""),
        "titolo_confronto": f"Confronto con {d['prev_label']}",
        "sottotitolo_confronto": f"Visualizzazioni {_p(dl.get('views'))}, persone raggiunte {_p(dl.get('reach'))}, interazioni {_p(dl.get('total_interactions'))}.",
        "nota_confronto": "Le variazioni dipendono da quanti contenuti sono stati pubblicati, dai temi scelti e da come Instagram distribuisce i contenuti nel periodo.",
        "titolo_top": f"Il contenuto più visto ha raggiunto {_mila(top['reach'])} persone" if top else "I contenuti migliori",
        "sottotitolo_top": (f"«{top['title']}» ({top['format']} del {top['date']}) è il contenuto con più account raggiunti; "
                            "a destra quelli che hanno generato più conversazione.") if top else "",
        "titolo_pubblico": "Chi segue il profilo",
        "sottotitolo_pubblico": "Provenienza, età e genere dei follower secondo Instagram.",
        "ha_funzionato": good or ["Presenza costante del profilo nel periodo."],
        "dove_crescere": grow or ["Consolidare i formati migliori aumentando la regolarità delle uscite."],
        "titolo_proposte": f"Proposte operative per {next_label.split(' ')[0]}",
        "proposte": proposals[:6],
    }


def build_monthly_client(db: Session, client: Client, month_start: date, fetch: bool = True, transport=None,  # noqa: F811
                         include_campaigns: bool = False) -> Report:
    start, end = month_bounds(month_start)
    return build_client_report(db, client, start, end, fetch=fetch, transport=transport, include_campaigns=include_campaigns)
