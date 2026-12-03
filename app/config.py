"""Configurazione centralizzata (variabili d'ambiente / file .env)."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BASE_DIR / ".env", env_file_encoding="utf-8", extra="ignore")

    # --- Applicazione ---
    app_name: str = "Alchimia Social Performance Manager"
    agency_name: str = "Alchimia Studio"
    base_url: str = "http://localhost:8000"  # URL pubblico (serve per il redirect OAuth)
    secret_key: str = "change-me"  # firma dei cookie di sessione
    encryption_key: str = ""  # chiave Fernet per cifrare i token Meta (obbligatoria in produzione)
    database_url: str = f"sqlite:///{BASE_DIR / 'data' / 'alchimia.db'}"
    data_dir: Path = BASE_DIR / "data"
    timezone: str = "Europe/Rome"
    env: str = "development"  # development | production | test
    # primo amministratore creato all'avvio se non esistono utenti (comodo su Railway/Render)
    admin_email: str = ""
    admin_password: str = ""

    # --- Meta / Instagram API with Instagram Login ---
    meta_app_id: str = ""  # "Instagram App ID" (Dashboard app > Instagram > API setup with Instagram login)
    meta_app_secret: str = ""  # "Instagram App Secret"
    meta_graph_version: str = "v25.0"
    meta_graph_host: str = "https://graph.instagram.com"  # Instagram Login
    meta_fb_graph_host: str = "https://graph.facebook.com"  # Facebook Login / Business Manager (System User)
    business_auto_create_clients: bool = True  # crea un cliente per ogni nuovo account trovato nel Business Manager
    meta_oauth_authorize_url: str = "https://www.instagram.com/oauth/authorize"
    meta_oauth_token_url: str = "https://api.instagram.com/oauth/access_token"
    meta_scopes: str = "instagram_business_basic,instagram_business_manage_insights"
    # Meta aggrega i dati "day" sul fuso del Pacifico (end_time 07:00/08:00 UTC)
    meta_insights_tz: str = "America/Los_Angeles"
    backfill_days: int = 90  # giorni di storico account recuperati al primo collegamento
    backfill_media: int = 120  # numero massimo di contenuti recuperati al primo collegamento
    token_refresh_days_before: int = 15

    # --- AI (Claude) ---
    anthropic_api_key: str = ""
    ai_model: str = "claude-opus-5-5"
    ai_effort: str = "high"
    ai_enabled: bool = True

    # --- Email (invio report approvati) ---
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_starttls: bool = True

    # --- Scheduler ---
    run_scheduler_in_web: bool = False  # true su Railway/Render: automazioni nello stesso processo della dashboard
    daily_hour: int = 6
    daily_minute: int = 15
    weekly_day: str = "mon"
    weekly_hour: int = 7
    monthly_day: int = 2  # il 2 del mese: i dati dell'ultimo giorno sono consolidati (ritardo fino a 48h)
    monthly_hour: int = 8

    @property
    def ai_available(self) -> bool:
        return self.ai_enabled and bool(self.anthropic_api_key)

    @property
    def media_dir(self) -> Path:
        p = self.data_dir / "media"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def reports_dir(self) -> Path:
        p = self.data_dir / "reports"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def oauth_redirect_uri(self) -> str:
        return self.base_url.rstrip("/") + "/oauth/instagram/callback"


def _ensure_keys(s: Settings) -> None:
    """Se SECRET_KEY / ENCRYPTION_KEY non sono impostate, le genera una volta e le conserva nel disco persistente."""
    import json
    import secrets

    if s.env == "test" or (s.encryption_key and s.secret_key not in ("", "change-me")):
        return
    path = s.data_dir / ".keys.json"
    try:
        keys = json.loads(path.read_text()) if path.exists() else {}
    except ValueError:
        keys = {}
    if not keys:
        from cryptography.fernet import Fernet
        keys = {"secret_key": secrets.token_urlsafe(48), "encryption_key": Fernet.generate_key().decode()}
        path.write_text(json.dumps(keys))
        path.chmod(0o600)
    if s.secret_key in ("", "change-me"):
        s.secret_key = keys["secret_key"]
    if not s.encryption_key:
        s.encryption_key = keys["encryption_key"]


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    s.data_dir.mkdir(parents=True, exist_ok=True)
    _ensure_keys(s)
    return s
