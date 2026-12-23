import uuid
from datetime import datetime, timezone

from sqlalchemy import BigInteger, Boolean, JSON, DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def now() -> datetime:
    return datetime.now(timezone.utc)


def new_id() -> str:
    return uuid.uuid4().hex


def TZDateTime() -> DateTime:  # noqa: N802
    return DateTime(timezone=True)


def aware(dt: datetime | None) -> datetime | None:
    """SQLite rend des datetimes sans fuseau : on les considère en UTC."""
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(254), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(80))
    password_hash: Mapped[str] = mapped_column(String(255))   # vide : compte sans mot de passe
    locale: Mapped[str | None] = mapped_column(String(8), nullable=True)   # langue choisie (sinon celle du navigateur)
    # version des CGU / politique de confidentialité acceptée, et quand
    terms_version: Mapped[str | None] = mapped_column(String(20), nullable=True)
    terms_accepted_at: Mapped[datetime | None] = mapped_column(TZDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime(), default=now)
    # relais de connexion (relay_usage.py) : vide = limites habituelles, « always » = sans plafond mensuel, « blocked »
    relay_access: Mapped[str | None] = mapped_column(String(10), nullable=True)

    devices: Mapped[list["Device"]] = relationship(back_populates="owner")


class PasswordReset(Base):
    """Lien « mot de passe oublié » : seule son empreinte est gardée ; usage unique, une heure."""
    __tablename__ = "password_resets"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime(), default=now)
    expires_at: Mapped[datetime] = mapped_column(TZDateTime())


class PendingSignup(Base):
    """Inscription en attente : le compte n'existe qu'une fois l'adresse e-mail confirmée par le lien envoyé.
    Seule l'empreinte du lien est stockée ; elle expire au bout de 24 heures."""
    __tablename__ = "pending_signups"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    email: Mapped[str] = mapped_column(String(254), index=True)
    name: Mapped[str] = mapped_column(String(80))
    password_hash: Mapped[str] = mapped_column(String(255), default="")
    locale: Mapped[str | None] = mapped_column(String(8), nullable=True)
    terms_version: Mapped[str | None] = mapped_column(String(20), nullable=True)
    go: Mapped[str] = mapped_column(String(200), default="")             # page où reprendre après confirmation
    created_at: Mapped[datetime] = mapped_column(TZDateTime(), default=now)
    expires_at: Mapped[datetime] = mapped_column(TZDateTime())


class OAuthState(Base):
    """Autorisation demandée à un autre service (Discord) en cours : valable 10 minutes, utilisable une seule fois."""
    __tablename__ = "oauth_states"
    state_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    provider: Mapped[str] = mapped_column(String(16))
    verifier: Mapped[str] = mapped_column(String(128), default="")      # PKCE
    nonce: Mapped[str] = mapped_column(String(64), default="")          # OpenID Connect
    go: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(TZDateTime(), default=now)
    expires_at: Mapped[datetime] = mapped_column(TZDateTime())


class AuthSession(Base):
    __tablename__ = "sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime(), default=now)
    expires_at: Mapped[datetime] = mapped_column(TZDateTime())
    user_agent: Mapped[str] = mapped_column(String(255), default="")

    user: Mapped[User] = relationship()


class PushSubscription(Base):
    """Navigateur ou téléphone d'un aidant qui accepte les notifications (voir push.py)."""
    __tablename__ = "push_subscriptions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    endpoint: Mapped[str] = mapped_column(Text, unique=True)          # adresse chez Apple, Google, Mozilla, Microsoft
    p256dh: Mapped[str] = mapped_column(String(120))
    auth: Mapped[str] = mapped_column(String(40))
    # Session qui l'a créé : se déconnecter le supprime. Une session simplement expirée, non : l'aidant compte sur
    # ces notifications. D'où l'absence de clé étrangère.
    session_hash: Mapped[str] = mapped_column(String(64), index=True)
    locale: Mapped[str | None] = mapped_column(String(8), nullable=True)
    user_agent: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(TZDateTime(), default=now)
    seen_at: Mapped[datetime] = mapped_column(TZDateTime(), default=now)


class NotificationChannel(Base):
    """Autre façon de prévenir un aidant : e-mail, salon ou message privé Discord (voir channels.py)."""
    __tablename__ = "notification_channels"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20))                     # email, discord_channel, discord_dm
    label: Mapped[str] = mapped_column(String(80), default="")
    target: Mapped[str] = mapped_column(String(32), default="")       # identifiant du webhook ou de la conversation
    secret: Mapped[str] = mapped_column(Text, default="")             # jeton du webhook, chiffré
    managed: Mapped[bool] = mapped_column(Boolean, default=False)     # webhook créé pour nous : retiré avec le canal
    events: Mapped[str] = mapped_column(String(40), default="help,message,alert")
    only_away: Mapped[bool] = mapped_column(Boolean, default=False)   # seulement si le tableau de bord n'est pas à l'écran
    problem: Mapped[str | None] = mapped_column(String(20), nullable=True)      # « gone » : Discord n'en veut plus
    created_at: Mapped[datetime] = mapped_column(TZDateTime(), default=now)


class EnrollmentCode(Base):
    __tablename__ = "enrollment_codes"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    label: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(TZDateTime(), default=now)
    expires_at: Mapped[datetime] = mapped_column(TZDateTime())
    used_at: Mapped[datetime | None] = mapped_column(TZDateTime(), nullable=True)
    device_id: Mapped[str | None] = mapped_column(String(32), nullable=True)


class Device(Base):
    __tablename__ = "devices"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    label: Mapped[str] = mapped_column(String(80))
    hostname: Mapped[str] = mapped_column(String(255), default="")
    os: Mapped[str] = mapped_column(String(255), default="")
    agent_version: Mapped[str] = mapped_column(String(32), default="")
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime(), default=now)
    last_seen_at: Mapped[datetime | None] = mapped_column(TZDateTime(), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(TZDateTime(), nullable=True)
    # la personne aidée a été informée de ce que fait Help Me, à l'installation (RGPD, art. 13)
    informed_at: Mapped[datetime | None] = mapped_column(TZDateTime(), nullable=True)

    owner: Mapped[User] = relationship(back_populates="devices")
    snapshots: Mapped[list["Snapshot"]] = relationship(back_populates="device", cascade="all, delete-orphan")


class Snapshot(Base):
    __tablename__ = "snapshots"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    device_id: Mapped[str] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime(), default=now, index=True)
    trigger: Mapped[str] = mapped_column(String(20), default="button")
    active_window: Mapped[str] = mapped_column(Text, default="")
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    screenshot_file: Mapped[str | None] = mapped_column(String(255), nullable=True)
    seen_at: Mapped[datetime | None] = mapped_column(TZDateTime(), nullable=True)

    device: Mapped[Device] = relationship(back_populates="snapshots")


class ControlSession(Base):
    """Journal des prises de contrôle : qui, quel appareil, quand, accordée ou non, durée."""
    __tablename__ = "control_sessions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    device_id: Mapped[str] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), index=True)
    requested_at: Mapped[datetime] = mapped_column(TZDateTime(), default=now)
    accepted_at: Mapped[datetime | None] = mapped_column(TZDateTime(), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(TZDateTime(), nullable=True)
    end_reason: Mapped[str] = mapped_column(String(40), default="")


class RelayUsage(Base):
    """Ce qu'un aidant a fait passer par le relais de connexion, mois par mois (voir relay_usage.py). À part du journal
    des prises de contrôle, qui disparaît avec l'ordinateur : retirer un ordinateur ne remet pas le compteur à zéro."""
    __tablename__ = "relay_usage"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    month: Mapped[str] = mapped_column(String(7), primary_key=True, index=True)      # « 2026-12 » (UTC)
    sessions: Mapped[int] = mapped_column(default=0)
    seconds: Mapped[int] = mapped_column(default=0)
    bytes: Mapped[int] = mapped_column(BigInteger, default=0)


class Message(Base):
    """Messagerie permanente entre l'aidant et l'appareil aidé (texte, message vocal, photo d'écran)."""
    __tablename__ = "messages"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    device_id: Mapped[str] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), index=True)
    sender: Mapped[str] = mapped_column(String(10))                 # "helper" ou "device"
    kind: Mapped[str] = mapped_column(String(10), default="text")   # text, audio, image
    text: Mapped[str] = mapped_column(Text, default="")
    file: Mapped[str | None] = mapped_column(String(255), nullable=True)
    mime: Mapped[str] = mapped_column(String(40), default="")
    duration_s: Mapped[float | None] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime(), default=now, index=True)
    read_at: Mapped[datetime | None] = mapped_column(TZDateTime(), nullable=True)
    # aidant qui a écrit (plusieurs aidants peuvent partager un ordinateur)
    author_id: Mapped[str | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    author: Mapped[User | None] = relationship()


class Alert(Base):
    """Alerte de sécurité levée par l'agent (arnaque probable, outil de prise en main inconnu…)."""
    __tablename__ = "alerts"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    device_id: Mapped[str] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(30))            # remote_tool, scam_page, remote_banking
    severity: Mapped[str] = mapped_column(String(10), default="warning")
    title: Mapped[str] = mapped_column(String(200), default="")
    detail: Mapped[str] = mapped_column(Text, default="")
    tool: Mapped[str] = mapped_column(String(80), default="")  # exécutable concerné (outil de prise en main)
    suppressed: Mapped[bool] = mapped_column(default=False)    # outil autorisé par l'aidant : rien affiché chez l'aidé
    # pour traduire l'alerte dans la langue de chaque aidant : nom lisible de l'outil, élément repéré tel quel
    # (titre de page, phrase lue à l'écran) et sa source (title ou screen)
    label: Mapped[str | None] = mapped_column(String(80), nullable=True)
    evidence: Mapped[str | None] = mapped_column(String(300), nullable=True)
    evidence_source: Mapped[str | None] = mapped_column(String(10), nullable=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime(), default=now, index=True)
    seen_at: Mapped[datetime | None] = mapped_column(TZDateTime(), nullable=True)


class DevicePolicy(Base):
    """Réglages de l'aidant pour un appareil (outils de prise en main qu'il utilise lui-même, par ex.)."""
    __tablename__ = "device_policies"
    device_id: Mapped[str] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), primary_key=True)
    allowed_tools: Mapped[list] = mapped_column(JSON, default=list)


class RepairAction(Base):
    """Réparation en un clic demandée par l'aidant (catalogue fermé, jamais de commande libre)."""
    __tablename__ = "repair_actions"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    device_id: Mapped[str] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(30))
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    state: Mapped[str] = mapped_column(String(10), default="running")   # running, done, failed
    result: Mapped[str] = mapped_column(Text, default="")
    # résultat traduisible : `result` est alors une phrase-modèle française ({app}, {n}…) et voici ses valeurs
    result_vars: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    source: Mapped[str] = mapped_column(String(10), default="manual")   # manual, diagnosis
    created_by: Mapped[str] = mapped_column(String(32), default="")
    created_at: Mapped[datetime] = mapped_column(TZDateTime(), default=now, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(TZDateTime(), nullable=True)


class Diagnosis(Base):
    """Pré-diagnostic d'une demande d'aide par IA (capture + état de la machine)."""
    __tablename__ = "diagnoses"
    snapshot_id: Mapped[str] = mapped_column(ForeignKey("snapshots.id", ondelete="CASCADE"), primary_key=True)
    state: Mapped[str] = mapped_column(String(10), default="pending")   # pending, done, failed
    summary: Mapped[str] = mapped_column(Text, default="")
    cause: Mapped[str] = mapped_column(Text, default="")
    urgency: Mapped[str] = mapped_column(String(10), default="")
    steps: Mapped[list] = mapped_column(JSON, default=list)
    actions: Mapped[list] = mapped_column(JSON, default=list)
    scam_suspected: Mapped[bool] = mapped_column(default=False)
    model: Mapped[str] = mapped_column(String(60), default="")
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(TZDateTime(), default=now)


class AppSetting(Base):
    """Réglage global modifiable depuis l'administration (prend le pas sur la valeur par défaut du fichier .env)."""
    __tablename__ = "app_settings"
    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_by: Mapped[str] = mapped_column(String(32), default="")
    updated_at: Mapped[datetime] = mapped_column(TZDateTime(), default=now, onupdate=now)


class DeviceMember(Base):
    """Aidant avec qui le propriétaire partage un ordinateur (le propriétaire, lui, est Device.owner_id)."""
    __tablename__ = "device_members"
    device_id: Mapped[str] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True)
    added_by: Mapped[str] = mapped_column(String(32), default="")
    created_at: Mapped[datetime] = mapped_column(TZDateTime(), default=now)

    user: Mapped[User] = relationship()


class DeviceInvite(Base):
    """Lien d'invitation à partager un ordinateur : à usage unique, valable 7 jours, seul son empreinte est stockée."""
    __tablename__ = "device_invites"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    device_id: Mapped[str] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    note: Mapped[str] = mapped_column(String(80), default="")       # « Pour Julie », visible du propriétaire
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(TZDateTime(), default=now)
    expires_at: Mapped[datetime] = mapped_column(TZDateTime())
    used_at: Mapped[datetime | None] = mapped_column(TZDateTime(), nullable=True)
    used_by: Mapped[str | None] = mapped_column(String(32), nullable=True)

    creator: Mapped[User] = relationship()
    device: Mapped[Device] = relationship()


class AIUsage(Base):
    """Une analyse facturée par le fournisseur d'IA : sert aux quotas et au suivi des coûts."""
    __tablename__ = "ai_usage"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    device_id: Mapped[str | None] = mapped_column(ForeignKey("devices.id", ondelete="SET NULL"), nullable=True, index=True)
    snapshot_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(TZDateTime(), default=now, index=True)
    provider: Mapped[str] = mapped_column(String(10))
    model: Mapped[str] = mapped_column(String(80), default="")
    input_tokens: Mapped[int] = mapped_column(default=0)
    output_tokens: Mapped[int] = mapped_column(default=0)
    cost_usd: Mapped[float] = mapped_column(default=0.0)
