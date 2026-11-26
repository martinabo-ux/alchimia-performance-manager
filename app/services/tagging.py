"""Classificazione qualitativa dei contenuti: argomento, rubrica, tipologia, hook, stile, persone, CTA.

L'API Instagram non fornisce queste informazioni: vengono ricavate da didascalia + anteprima
(Claude, con visione) oppure, senza AI, da euristiche sulla didascalia. Il team può correggere
manualmente ogni classificazione; le correzioni manuali non vengono mai sovrascritte.
"""
from __future__ import annotations

import logging
import re
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Client, IgAccount, Media, MediaTags
from app.services import ai
from app.services.sync import thumb_path

log = logging.getLogger("alchimia.tagging")

INTENTS = ["informativo", "educativo", "promozionale", "emozionale", "intrattenimento", "community"]
HOOK_TYPES = ["domanda", "affermazione forte", "numero/lista", "problema-soluzione", "curiosità/mistero",
              "tutorial/how-to", "dietro le quinte", "testimonianza", "trend/audio", "prima-dopo", "offerta", "nessuno"]
STYLES = ["persona che parla in camera", "voiceover", "testo a schermo", "solo visual/estetico", "intervista",
          "UGC/testimonianza", "grafica/infografica", "foto prodotto", "foto lifestyle", "slide testuali"]
PEOPLE = ["nessuna", "presente", "parla_in_camera"]
CTAS = ["nessuna", "commenta", "salva", "condividi", "link in bio", "DM/messaggio", "acquista/prenota", "segui", "tagga"]


class TagResult(BaseModel):
    topic: str = Field(description="Argomento specifico in 2-6 parole")
    pillar: str = Field(description="Uno dei pilastri editoriali del cliente, o 'altro'")
    intent: Literal["informativo", "educativo", "promozionale", "emozionale", "intrattenimento", "community"]
    hook_text: str = Field(description="La frase/elemento d'apertura che deve fermare lo scroll (prima riga o testo visibile nell'anteprima)")
    hook_type: Literal["domanda", "affermazione forte", "numero/lista", "problema-soluzione", "curiosità/mistero",
                       "tutorial/how-to", "dietro le quinte", "testimonianza", "trend/audio", "prima-dopo", "offerta", "nessuno"]
    communication_style: Literal["persona che parla in camera", "voiceover", "testo a schermo", "solo visual/estetico",
                                 "intervista", "UGC/testimonianza", "grafica/infografica", "foto prodotto",
                                 "foto lifestyle", "slide testuali"]
    people_presence: Literal["nessuna", "presente", "parla_in_camera"]
    cta_type: Literal["nessuna", "commenta", "salva", "condividi", "link in bio", "DM/messaggio", "acquista/prenota", "segui", "tagga"]
    cta_text: str = Field(description="Testo della CTA se presente, altrimenti stringa vuota")
    confidence: float = Field(description="0-1: quanto sei sicuro della classificazione (bassa se l'anteprima non basta)")


class TagBatch(BaseModel):
    items: list[TagResult]


_CTA_PATTERNS = [
    ("link in bio", r"link in bio|nel link|link nel profilo|bio"),
    ("acquista/prenota", r"prenota|acquista|compra|ordina|shop|sconto|codice"),
    ("DM/messaggio", r"\bdm\b|scrivici|messaggio|direct"),
    ("salva", r"salva (questo|il post)|salvalo|salvatelo|\bsalva\b"),
    ("condividi", r"condividi|manda(lo)? a|invia a"),
    ("commenta", r"commenta|scrivi(lo)? nei commenti|dimmi nei commenti|fammi sapere"),
    ("tagga", r"tagga"),
    ("segui", r"seguici|segui @|follow"),
]


_INTENT_PATTERNS = [
    ("promozionale", r"sconto|offerta|promo|-\d+%|acquista|prenota|disponibile da"),
    ("educativo", r"come |errori|consigli|guida|passaggi|tutorial|impara|spiegazione"),
    ("informativo", r"cosa (fa|è)|novità|scopri|sai che|ingredient"),
    ("emozionale", r"storia|grazie|emozion|giornata|dietro le quinte|famiglia|ricordo"),
]
_GENERIC_TAGS = {"instagood", "love", "photooftheday", "beauty", "skincare", "italy", "italia", "reels", "reel", "instagram", "fyp", "viral"}


def heuristic_tags(m: Media) -> dict:
    cap = (m.caption or "").strip()
    first = cap.split("\n", 1)[0][:200]
    low = cap.lower()
    cta = next((name for name, pat in _CTA_PATTERNS if re.search(pat, low)), "nessuna")
    hook_type = "domanda" if first.endswith("?") else "numero/lista" if re.match(r"^\s*\d+", first) else "nessuno"
    intent = ""
    for name, pat in _INTENT_PATTERNS:
        if re.search(pat, low):
            intent = name
            break
    if cta == "acquista/prenota":
        intent = "promozionale"
    hashtags = re.findall(r"#(\w+)", cap)
    # argomento: primo hashtag specifico (non generico), altrimenti vuoto (da classificare con AI o a mano)
    topic = next((h for h in hashtags if h.lower() not in _GENERIC_TAGS), "")
    return {"topic": topic, "pillar": "", "intent": intent, "hook_text": first, "hook_type": hook_type,
            "communication_style": "", "people_presence": "", "cta_type": cta, "cta_text": "",
            "confidence": 0.3, "_hashtags": hashtags}


def _client_profile_text(c: Client) -> str:
    pillars = ", ".join(c.content_pillars or []) or "non definiti"
    return (f"CLIENTE: {c.name}\nSettore: {c.sector or 'n/d'}\nPosizionamento: {c.positioning or 'n/d'}\n"
            f"Target: {c.target_audience or 'n/d'}\nTono di voce: {c.tone_of_voice or 'n/d'}\n"
            f"Pilastri editoriali: {pillars}\nObiettivi: {c.goals or 'n/d'}\nDa evitare: {c.avoid or 'n/d'}")


def tag_media(db: Session, media: list[Media], client: Client, force: bool = False) -> int:
    """Classifica i contenuti senza tag (o con tag non manuali se force). Ritorna quanti ne ha classificati."""
    todo = [m for m in media if (m.tags is None or (force and m.tags.source != "manual"))]
    if not todo:
        return 0
    done = 0
    for i in range(0, len(todo), 8):  # batch da 8 contenuti per chiamata
        batch = todo[i:i + 8]
        results: list[dict] | None = None
        source = "heuristic"
        try:
            content: list[dict] = [{"type": "text", "text": _client_profile_text(client) + "\n\nClassifica questi contenuti Instagram, nell'ordine dato. Usa l'anteprima per capire stile, presenza di persone e testo a schermo."}]
            for j, m in enumerate(batch, 1):
                content.append({"type": "text", "text": f"\n--- CONTENUTO {j} ---\nFormato: {m.format}\nData: {m.timestamp:%Y-%m-%d %H:%M}\nDidascalia:\n{(m.caption or '(nessuna)')[:2200]}"})
                p = thumb_path(m)
                if p:
                    blk = ai.image_block(p)
                    if blk:
                        content.append(blk)
            out = ai.generate(TagBatch, "Sei un content strategist senior di un'agenzia social italiana. Classifichi contenuti Instagram con precisione e coerenza.",
                              content, effort="low", max_tokens=8000)
            if len(out.items) == len(batch):
                results = [r.model_dump() for r in out.items]
                source = "ai"
        except ai.AIUnavailable as e:
            log.info("Tagging AI non disponibile (%s): uso euristiche", e)
        if results is None:
            results = [heuristic_tags(m) for m in batch]
        for m, r in zip(batch, results):
            r.pop("_hashtags", None)
            t = m.tags or MediaTags(media_id=m.id)
            for k, v in r.items():
                setattr(t, k, v)
            t.source = source
            if m.tags is None:
                db.add(t)
                m.tags = t
            done += 1
    db.flush()
    return done


def tag_client(db: Session, client: Client, limit: int = 200) -> int:
    media = list(db.scalars(select(Media).join(IgAccount).where(IgAccount.client_id == client.id, Media.format != "STORY")
                            .order_by(Media.timestamp.desc()).limit(limit)).all())
    return tag_media(db, media, client)
