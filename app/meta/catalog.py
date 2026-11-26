"""Catalogo delle metriche Instagram richieste (Instagram API with Instagram Login, Graph v25).

Le API Meta cambiano spesso nome e disponibilità delle metriche (es. `impressions` e `plays`
deprecate il 21/04/2025 e sostituite da `views`). Per questo:
  * le metriche sono dichiarate qui, in un solo punto;
  * il client esegue un "capability probing": se Meta rifiuta una metrica (errore #100),
    la metrica viene marcata come non disponibile per quell'account e le altre vengono
    comunque raccolte. Nessun valore viene inventato: il dato resta None.
"""
from __future__ import annotations

# --- Metriche account con metric_type=total_value, period=day (since/until) ---
ACCOUNT_TOTAL_VALUE_METRICS: list[str] = [
    "views",
    "reach",
    "total_interactions",
    "accounts_engaged",
    "likes",
    "comments",
    "saves",
    "shares",
    "replies",
    "reposts",
    "profile_links_taps",
    "profile_views",  # stato incerto nelle fonti 2026: verificata a runtime
]

# metriche con breakdown dedicato (richieste separatamente)
ACCOUNT_BREAKDOWN_METRICS: dict[str, str] = {
    "follows_and_unfollows": "follow_type",  # FOLLOWER = nuovi follow, NON_FOLLOWER = unfollow
}

# --- Metriche account time_series ---
# follower_count: nuovi follower per giorno, solo ultimi 30 giorni (escluso oggi), account con 100+ follower
ACCOUNT_TIME_SERIES_METRICS: list[str] = ["follower_count"]

# Metriche che hanno senso solo su un periodo (non sommabili tra giorni): richieste a Meta per l'intero range
PERIOD_DEDUP_METRICS: list[str] = ["reach", "accounts_engaged"]

# --- Metriche contenuto per tipologia ---
MEDIA_METRICS: dict[str, list[str]] = {
    "FEED": [  # immagine singola, video in feed, carosello
        "views", "reach", "likes", "comments", "saved", "shares", "total_interactions",
        "profile_visits", "follows", "profile_activity",
    ],
    "REELS": [
        "views", "reach", "likes", "comments", "saved", "shares", "total_interactions",
        "ig_reels_avg_watch_time", "ig_reels_video_view_total_time",
        # non documentate per i Reel in alcune fonti: verificate a runtime
        "profile_visits", "follows",
    ],
    "STORY": [
        "views", "reach", "replies", "shares", "total_interactions",
        "follows", "profile_visits", "profile_activity", "navigation",
    ],
}

# Campi del nodo IG Media
MEDIA_FIELDS = (
    "id,caption,media_type,media_product_type,media_url,thumbnail_url,permalink,timestamp,"
    "like_count,comments_count,children{id,media_type,media_url,thumbnail_url}"
)
PROFILE_FIELDS = "user_id,username,name,account_type,profile_picture_url,followers_count,follows_count,media_count"

# Facebook Login: il nodo IG User si legge per id (non esiste "me" per l'account Instagram)
PROFILE_FIELDS_FB = "id,username,name,profile_picture_url,followers_count,follows_count,media_count"

# Mappatura metrica API -> colonna del modello Media
MEDIA_METRIC_TO_COLUMN = {
    "views": "views",
    "reach": "reach",
    "likes": "likes",
    "comments": "comments",
    "saved": "saved",
    "shares": "shares",
    "total_interactions": "total_interactions",
    "profile_visits": "profile_visits",
    "follows": "follows",
    "ig_reels_avg_watch_time": "avg_watch_time_ms",
    "ig_reels_video_view_total_time": "total_watch_time_ms",
    "replies": "replies",
}

# Metriche/dati NON disponibili via API ufficiale (documentate in docs/01_ANALISI_TECNICA_API_META.md)
NOT_AVAILABLE = {
    "impressions": "Deprecata da Meta il 21/04/2025 per tutte le versioni: sostituita da 'views'.",
    "durata_reel": "Nessun campo 'duration' nel nodo IG Media: inserimento manuale o calcolo da media_url (ffprobe) quando disponibile.",
    "follower_persi_storici": "follows_and_unfollows non è disponibile per tutti gli account: in assenza, i follower persi sono stimati come (nuovi follower - crescita netta).",
    "testo_a_schermo_hook": "L'API non fornisce trascrizioni né testo a schermo: hook ricavato da didascalia + anteprima (AI) o inserito manualmente.",
    "dati_competitor": "Insights di account terzi non accessibili (Business Discovery fornisce solo dati pubblici e richiede Facebook Login).",
}


def media_product_key(media_product_type: str | None, media_type: str | None) -> str:
    mpt = (media_product_type or "FEED").upper()
    if mpt == "REELS":
        return "REELS"
    if mpt == "STORY":
        return "STORY"
    return "FEED"


def content_format(media_product_type: str | None, media_type: str | None) -> str:
    mpt = (media_product_type or "").upper()
    mt = (media_type or "").upper()
    if mpt == "STORY":
        return "STORY"
    if mpt == "REELS":
        return "REEL"
    if mt == "CAROUSEL_ALBUM":
        return "CAROUSEL"
    if mt == "VIDEO":
        return "REEL"  # dal 2022 i video in feed vengono pubblicati come Reel
    return "IMAGE"


FORMAT_LABELS = {"REEL": "Reel", "CAROUSEL": "Carosello", "IMAGE": "Post statico", "STORY": "Storia", "VIDEO": "Video"}
