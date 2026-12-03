"""Modello dati.

Principi:
- ogni cliente (Client) è indipendente e può avere uno o più account Instagram (IgAccount);
- le metriche account sono salvate per giorno (AccountDailyMetric) -> storico illimitato lato nostro,
  anche oltre la finestra di 2 anni conservata da Meta;
- le metriche dei contenuti sono salvate come snapshot nel tempo (MediaInsightSnapshot) per poter
  confrontare i contenuti "a parità di età" (es. un Reel di 24h con altri Reel a 24h);
- i valori "None" significano "non disponibile dall'API" e non vengono MAI sostituiti con 0.
"""
from __future__ import annotations

from datetime import date, datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True)
    name: Mapped[str] = mapped_column(String(255), default="")
    password_hash: Mapped[str] = mapped_column(String(255))
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Client(Base):
    __tablename__ = "clients"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    slug: Mapped[str] = mapped_column(String(120), unique=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Profilo strategico: alimenta il motore AI per consigli specifici e non generici
    sector: Mapped[str] = mapped_column(String(255), default="")
    positioning: Mapped[str] = mapped_column(Text, default="")
    target_audience: Mapped[str] = mapped_column(Text, default="")
    tone_of_voice: Mapped[str] = mapped_column(Text, default="")
    content_pillars: Mapped[list] = mapped_column(JSON, default=list)  # rubriche/pilastri editoriali
    goals: Mapped[str] = mapped_column(Text, default="")  # obiettivi di business e social
    avoid: Mapped[str] = mapped_column(Text, default="")  # temi/toni da evitare
    competitors: Mapped[str] = mapped_column(Text, default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    report_recipients: Mapped[str] = mapped_column(Text, default="")  # email separate da virgola
    brand_color: Mapped[str] = mapped_column(String(16), default="#6b4eff")
    weekly_posts_target: Mapped[int | None] = mapped_column(Integer, nullable=True, default=3)  # obiettivo contenuti/settimana
    # link di collegamento da inviare al cliente
    connect_token: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    connect_token_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    accounts: Mapped[list["IgAccount"]] = relationship(back_populates="client", cascade="all, delete-orphan")
    reports: Mapped[list["Report"]] = relationship(back_populates="client", cascade="all, delete-orphan")


class IgAccount(Base):
    __tablename__ = "ig_accounts"
    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"))
    ig_user_id: Mapped[str] = mapped_column(String(64), unique=True)
    username: Mapped[str] = mapped_column(String(255), default="")
    name: Mapped[str] = mapped_column(String(255), default="")
    account_type: Mapped[str] = mapped_column(String(32), default="")  # BUSINESS | MEDIA_CREATOR
    profile_picture_url: Mapped[str] = mapped_column(Text, default="")
    followers_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    follows_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    media_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # token cifrato con Fernet, mai esposto in UI o log
    token_encrypted: Mapped[str] = mapped_column(Text)
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    token_refreshed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    granted_scopes: Mapped[str] = mapped_column(Text, default="")
    # connected | needs_reauth | error | paused
    status: Mapped[str] = mapped_column(String(32), default="connected")
    status_message: Mapped[str] = mapped_column(Text, default="")
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # disponibilità effettiva delle metriche per questo account (capability probing)
    metric_availability: Mapped[dict] = mapped_column(JSON, default=dict)
    # pubblico: {"country": {...}, "age": {...}, "gender": {...}, "fetched_at": iso}
    audience: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    # instagram_login (link al cliente) | facebook_login (Business Manager / System User)
    api_kind: Mapped[str] = mapped_column(String(32), default="instagram_login")
    connection_id: Mapped[int | None] = mapped_column(ForeignKey("business_connections.id", ondelete="SET NULL"), nullable=True)
    page_id: Mapped[str] = mapped_column(String(64), default="")
    page_name: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    client: Mapped[Client] = relationship(back_populates="accounts")
    connection: Mapped["BusinessConnection | None"] = relationship(back_populates="accounts")
    media: Mapped[list["Media"]] = relationship(back_populates="account", cascade="all, delete-orphan")


class BusinessConnection(Base):
    """Collegamento al Business Manager dell'agenzia tramite token di un System User (non scade)."""

    __tablename__ = "business_connections"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255), default="Business Manager")
    system_user_id: Mapped[str] = mapped_column(String(64), default="")
    system_user_name: Mapped[str] = mapped_column(String(255), default="")
    token_encrypted: Mapped[str] = mapped_column(Text)
    permissions: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(32), default="connected")  # connected | error
    status_message: Mapped[str] = mapped_column(Text, default="")
    last_discovery_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_discovery: Mapped[dict] = mapped_column(JSON, default=dict)  # account trovati all'ultima lettura
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    accounts: Mapped[list[IgAccount]] = relationship(back_populates="connection")


class AccountDailyMetric(Base):
    """Metriche account per giorno (giorno Meta). None = non disponibile."""

    __tablename__ = "account_daily_metrics"
    __table_args__ = (UniqueConstraint("account_id", "day"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("ig_accounts.id", ondelete="CASCADE"), index=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    views: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reach: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_interactions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    accounts_engaged: Mapped[int | None] = mapped_column(Integer, nullable=True)
    likes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    comments: Mapped[int | None] = mapped_column(Integer, nullable=True)
    saves: Mapped[int | None] = mapped_column(Integer, nullable=True)
    shares: Mapped[int | None] = mapped_column(Integer, nullable=True)
    replies: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reposts: Mapped[int | None] = mapped_column(Integer, nullable=True)
    profile_views: Mapped[int | None] = mapped_column(Integer, nullable=True)
    profile_links_taps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    follows: Mapped[int | None] = mapped_column(Integer, nullable=True)  # da follows_and_unfollows
    unfollows: Mapped[int | None] = mapped_column(Integer, nullable=True)  # da follows_and_unfollows
    new_followers: Mapped[int | None] = mapped_column(Integer, nullable=True)  # da follower_count
    followers_total: Mapped[int | None] = mapped_column(Integer, nullable=True)  # snapshot followers_count
    followers_estimated: Mapped[bool] = mapped_column(Boolean, default=False)  # ricostruito a ritroso da follows/unfollows
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class PeriodMetric(Base):
    """Totali di periodo richiesti direttamente a Meta (reach deduplicata su settimana/mese)."""

    __tablename__ = "period_metrics"
    __table_args__ = (UniqueConstraint("account_id", "start", "end", "metric"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("ig_accounts.id", ondelete="CASCADE"), index=True)
    start: Mapped[date] = mapped_column(Date)
    end: Mapped[date] = mapped_column(Date)  # incluso
    metric: Mapped[str] = mapped_column(String(64))
    value: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Media(Base):
    __tablename__ = "media"
    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("ig_accounts.id", ondelete="CASCADE"), index=True)
    ig_media_id: Mapped[str] = mapped_column(String(64), unique=True)
    media_type: Mapped[str] = mapped_column(String(32))  # IMAGE | VIDEO | CAROUSEL_ALBUM
    media_product_type: Mapped[str] = mapped_column(String(32), default="FEED")  # FEED | REELS | STORY | AD
    format: Mapped[str] = mapped_column(String(32), index=True)  # REEL | CAROUSEL | IMAGE | VIDEO | STORY
    caption: Mapped[str] = mapped_column(Text, default="")
    permalink: Mapped[str] = mapped_column(Text, default="")
    timestamp: Mapped[datetime] = mapped_column(DateTime, index=True)  # UTC naive
    children_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    thumbnail_path: Mapped[str] = mapped_column(Text, default="")  # copia locale (le URL CDN scadono)
    duration_sec: Mapped[float | None] = mapped_column(Float, nullable=True)  # non fornita dall'API: manuale/ffprobe
    # ultimi valori (denormalizzati per velocità)
    like_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    comments_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    views: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reach: Mapped[int | None] = mapped_column(Integer, nullable=True)
    likes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    comments: Mapped[int | None] = mapped_column(Integer, nullable=True)
    saved: Mapped[int | None] = mapped_column(Integer, nullable=True)
    shares: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_interactions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    profile_visits: Mapped[int | None] = mapped_column(Integer, nullable=True)
    follows: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bio_link_clicks: Mapped[int | None] = mapped_column(Integer, nullable=True)  # profile_activity/bio_link_clicked
    avg_watch_time_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    total_watch_time_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    replies: Mapped[int | None] = mapped_column(Integer, nullable=True)  # stories
    followers_at_publish: Mapped[int | None] = mapped_column(Integer, nullable=True)
    insights_updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    insights_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    account: Mapped[IgAccount] = relationship(back_populates="media")
    tags: Mapped["MediaTags | None"] = relationship(back_populates="media", uselist=False, cascade="all, delete-orphan")
    snapshots: Mapped[list["MediaInsightSnapshot"]] = relationship(
        back_populates="media", cascade="all, delete-orphan", order_by="MediaInsightSnapshot.age_hours"
    )


class MediaInsightSnapshot(Base):
    __tablename__ = "media_insight_snapshots"
    id: Mapped[int] = mapped_column(primary_key=True)
    media_id: Mapped[int] = mapped_column(ForeignKey("media.id", ondelete="CASCADE"), index=True)
    captured_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    age_hours: Mapped[float] = mapped_column(Float)
    values: Mapped[dict] = mapped_column(JSON, default=dict)

    media: Mapped[Media] = relationship(back_populates="snapshots")


class MediaTags(Base):
    """Classificazione qualitativa del contenuto (AI + correzione manuale)."""

    __tablename__ = "media_tags"
    id: Mapped[int] = mapped_column(primary_key=True)
    media_id: Mapped[int] = mapped_column(ForeignKey("media.id", ondelete="CASCADE"), unique=True)
    topic: Mapped[str] = mapped_column(String(255), default="")
    pillar: Mapped[str] = mapped_column(String(255), default="")
    intent: Mapped[str] = mapped_column(String(32), default="")  # informativo|educativo|promozionale|emozionale|intrattenimento|community
    hook_text: Mapped[str] = mapped_column(Text, default="")
    hook_type: Mapped[str] = mapped_column(String(64), default="")
    communication_style: Mapped[str] = mapped_column(String(64), default="")
    people_presence: Mapped[str] = mapped_column(String(32), default="")  # nessuna|presente|parla_in_camera
    cta_type: Mapped[str] = mapped_column(String(32), default="")
    cta_text: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(String(16), default="ai")  # ai | heuristic | manual
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    media: Mapped[Media] = relationship(back_populates="tags")


class Report(Base):
    __tablename__ = "reports"
    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int | None] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), nullable=True, index=True)
    # daily_digest (agenzia) | weekly | monthly_client | monthly_internal | ped
    kind: Mapped[str] = mapped_column(String(32), index=True)
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    title: Mapped[str] = mapped_column(String(255), default="")
    # internal | draft | approved | sent
    status: Mapped[str] = mapped_column(String(16), default="internal")
    data: Mapped[dict] = mapped_column(JSON, default=dict)  # fatti calcolati (numeri verificabili)
    narrative: Mapped[dict] = mapped_column(JSON, default=dict)  # testi interpretativi
    narrative_source: Mapped[str] = mapped_column(String(16), default="rules")  # ai | rules
    pdf_path: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    approved_by: Mapped[str] = mapped_column(String(255), default="")
    approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sent_to: Mapped[str] = mapped_column(Text, default="")
    agency_notes: Mapped[str] = mapped_column(Text, default="")  # note editabili prima dell'approvazione

    client: Mapped[Client | None] = relationship(back_populates="reports")


class Alert(Base):
    __tablename__ = "alerts"
    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int | None] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), nullable=True, index=True)
    account_id: Mapped[int | None] = mapped_column(ForeignKey("ig_accounts.id", ondelete="CASCADE"), nullable=True)
    kind: Mapped[str] = mapped_column(String(48))  # drop | spike | token | sync_error | outperformer | underperformer
    severity: Mapped[str] = mapped_column(String(16), default="info")  # info | warning | critical | positive
    message: Mapped[str] = mapped_column(Text)
    dedupe_key: Mapped[str] = mapped_column(String(255), default="", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    resolved: Mapped[bool] = mapped_column(Boolean, default=False)


class SyncRun(Base):
    __tablename__ = "sync_runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int | None] = mapped_column(ForeignKey("ig_accounts.id", ondelete="CASCADE"), nullable=True, index=True)
    job: Mapped[str] = mapped_column(String(48))  # sync_full | sync_recent | token_refresh | daily | weekly | monthly
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="running")  # running | ok | partial | error
    api_calls: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str] = mapped_column(Text, default="")
    details: Mapped[dict] = mapped_column(JSON, default=dict)


class OAuthState(Base):
    __tablename__ = "oauth_states"
    id: Mapped[int] = mapped_column(primary_key=True)
    state: Mapped[str] = mapped_column(String(128), unique=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    used: Mapped[bool] = mapped_column(Boolean, default=False)
