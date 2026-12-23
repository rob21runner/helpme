"""Autres façons d'être prévenu, au choix de chaque aidant : e-mail, salon Discord, message privé Discord.

Comme pour les notifications sur l'appareil (push.py), on ne transmet que qui a besoin de quoi, et un lien : jamais le
texte d'un message ni une capture d'écran. Un canal ajouté ne sert qu'à la personne qui l'a ajouté.

Discord, dans un salon : la personne choisit le salon sur Discord, qui crée lui-même le lien d'envoi (« webhook ») au nom
et à l'image de notre application. En message privé : notre bot écrit à la personne, si Discord l'accepte ; un essai est
envoyé tout de suite pour le savoir. Sans application Discord réglée, on peut coller l'adresse d'un webhook.
"""
import asyncio
import logging
import os
import re
from dataclasses import dataclass
from urllib.parse import urlencode

import httpx
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import emails, mailer, push
from .config import get_settings
from .db import session_scope
from .i18n import DEFAULT, normalize_locale
from .models import Device, NotificationChannel, User
from .realtime import hub
from .security import limiter
from .sharing import helper_ids

log = logging.getLogger("helpme.channels")
EVENTS = ("help", "message", "alert")
MAX_PER_USER = 10
API = "https://discord.com/api/v10"
AUTHORIZE = "https://discord.com/oauth2/authorize"
WEBHOOK_URL = re.compile(r"https://(?:(?:canary|ptb)\.)?discord(?:app)?\.com/api(?:/v\d{1,2})?/webhooks/(\d{15,22})/([\w-]{50,120})/?")
ADMIN_EVENTS = ("relay_near", "relay_limit", "relay_total")         # à l'administrateur seul (voir relay_usage.py)
COLORS = {"help": 0xA3C7E4, "message": 0xB7E1CD, "alert": 0xD70015, "test": 0xA3C7E4}
SIGNS = {"help": "🛟", "message": "💬", "alert": "⚠️", "test": "👋"}
# (nombre, secondes) par ordinateur : dix messages d'affilée ne font pas dix e-mails
LIMITS = {"email": {"help": (3, 600), "message": (1, 600), "alert": (3, 3600)},
          "discord": {"help": (10, 600), "message": (1, 60), "alert": (10, 3600)}}
EMAILS_PER_DAY = 40         # par aidant : le service d'envoi est partagé avec les e-mails de compte
MAX_WAIT_S = 5

ACTION = {
    "fr": {"help": "Voir son écran", "message": "Lire le message", "alert": "Voir l'alerte"},
    "en": {"help": "See the screen", "message": "Read the message", "alert": "See the alert"},
    "es": {"help": "Ver su pantalla", "message": "Leer el mensaje", "alert": "Ver la alerta"},
    "de": {"help": "Bildschirm ansehen", "message": "Nachricht lesen", "alert": "Warnung ansehen"},
    "it": {"help": "Vedi lo schermo", "message": "Leggi il messaggio", "alert": "Vedi l'avviso"},
    "pt": {"help": "Ver o ecrã", "message": "Ler a mensagem", "alert": "Ver o alerta"},
}


SEE_FIGURES = {"fr": "Voir les chiffres", "en": "See the figures", "es": "Ver las cifras",
               "de": "Zahlen ansehen", "it": "Vedi i dati", "pt": "Ver os números"}


class DiscordError(Exception):
    """`gone` : Discord ne connaît plus ce salon, ou refuse le message pour de bon."""
    def __init__(self, status: int, gone: bool = False):
        super().__init__(f"Discord : HTTP {status}")
        self.status, self.gone = status, gone


# ------------------------------------------------------------------ secret du salon, chiffré dans la base
def _key() -> bytes:
    """Dans le dossier des données, jamais dans la base ni dans le dépôt. Perdue : il suffit de relier Discord à nouveau."""
    path = get_settings().data_dir / "channels.key"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, "wb") as f:
                f.write(AESGCM.generate_key(256))
    return path.read_bytes()


def seal(secret: str, owner: str) -> str:
    nonce = os.urandom(12)
    return push.b64(nonce + AESGCM(_key()).encrypt(nonce, secret.encode(), owner.encode()))


def unseal(sealed: str, owner: str) -> str | None:
    try:
        raw = push.unb64(sealed)
        return AESGCM(_key()).decrypt(raw[:12], raw[12:], owner.encode()).decode()
    except (InvalidTag, ValueError):
        return None


# ------------------------------------------------------------------ Discord
def can_connect() -> bool:
    s = get_settings()
    return bool(s.discord_client_id and s.discord_client_secret)


def can_dm() -> bool:
    return can_connect() and bool(get_settings().discord_bot_token)


def redirect_uri() -> str:
    return get_settings().public_url.rstrip("/") + "/api/notifications/discord/callback"


def authorize_url(state: str, dm: bool) -> str:
    q = {"client_id": get_settings().discord_client_id, "response_type": "code", "redirect_uri": redirect_uri(), "state": state}
    # message privé : l'application s'ajoute au compte de la personne, et à aucun serveur
    q |= {"scope": "identify applications.commands", "integration_type": "1"} if dm else {"scope": "webhook.incoming"}
    return f"{AUTHORIZE}?{urlencode(q)}"


def http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=10, follow_redirects=False)


async def _call(method: str, path: str, *, retry: bool = True, **kw) -> dict:
    async with http_client() as client:
        r = await client.request(method, API + path, **kw)
    if r.status_code == 429 and retry:
        try:
            wait = float(r.json().get("retry_after", 1))
        except (ValueError, TypeError, AttributeError):
            wait = 1.0
        if wait <= MAX_WAIT_S:
            await asyncio.sleep(max(wait, 0))
            return await _call(method, path, retry=False, **kw)
    if r.status_code >= 300:
        raise DiscordError(r.status_code, gone=r.status_code in (401, 403, 404))
    try:
        return r.json() if r.content else {}
    except ValueError:
        return {}


async def exchange(code: str) -> dict:
    s = get_settings()
    return await _call("POST", "/oauth2/token", data={"grant_type": "authorization_code", "code": code,
                                                      "redirect_uri": redirect_uri()},
                       auth=(s.discord_client_id, s.discord_client_secret))


async def open_dm(access_token: str) -> tuple[str, str]:
    """(identifiant de la conversation, nom de la personne) ; l'accès au compte ne sert qu'ici et n'est pas gardé."""
    me = await _call("GET", "/users/@me", headers={"Authorization": f"Bearer {access_token}"})
    dm = await _call("POST", "/users/@me/channels", json={"recipient_id": str(me["id"])}, headers=_bot())
    return str(dm["id"]), str(me.get("global_name") or me.get("username") or "")[:80]


def _bot() -> dict:
    return {"Authorization": f"Bot {get_settings().discord_bot_token}"}


def _plain(text: str) -> str:
    """Nom choisi par quelqu'un : ni mise en forme, ni lien, ni retour à la ligne."""
    return re.sub(r"([\\*_~`|\[\]()<>#])", r"\\\1", " ".join(text.split()))


def discord_message(kind: str, name: str, link: str, locale: str | None) -> dict:
    lang = normalize_locale(locale) or DEFAULT
    title, body = push.TEXTS[lang][kind]
    action = SEE_FIGURES[lang] if kind in ADMIN_EVENTS else ACTION[lang].get(kind)
    text = f"[{action}]({link})" if action else body
    return {"content": f"{SIGNS.get(kind, '📶')} **{title.format(name=_plain(name))}**",
            "embeds": [{"description": text, "color": COLORS.get(kind, COLORS["help"])}],
            "allowed_mentions": {"parse": []}}          # un ordinateur nommé « @everyone » ne dérange personne


async def send_discord(kind: str, target: str, secret: str, message: dict) -> None:
    if kind == "discord_dm":
        await _call("POST", f"/channels/{target}/messages", json=message, headers=_bot())
        return
    look = {"username": "Help Me."}
    base = get_settings().public_url.rstrip("/")
    if base.startswith("https://"):
        look["avatar_url"] = f"{base}/brand/logo/icon-512.png"
    await _call("POST", f"/webhooks/{target}/{secret}", json=message | look)


async def webhook_name(target: str, secret: str) -> str | None:
    """Nom donné à ce webhook sur Discord ; None s'il n'existe pas."""
    try:
        return str((await _call("GET", f"/webhooks/{target}/{secret}")).get("name") or "")[:80]
    except DiscordError:
        return None


def managed_webhooks(db: Session, user: User) -> list[tuple[str, str]]:
    """Liens d'envoi créés pour nous par Discord, à retirer des salons quand le compte disparaît."""
    pairs = ((c.target, unseal(c.secret, user.id)) for c in mine(db, user) if c.managed and c.secret)
    return [(target, secret) for target, secret in pairs if secret]


async def forget_webhook(target: str, secret: str) -> None:
    """Canal retiré : le lien d'envoi que Discord avait créé pour nous disparaît aussi du salon."""
    try:
        await _call("DELETE", f"/webhooks/{target}/{secret}")
    except (DiscordError, httpx.HTTPError) as e:
        log.info("webhook Discord déjà absent (%s)", type(e).__name__)


# ------------------------------------------------------------------ canaux d'un aidant
def mine(db: Session, user: User) -> list[NotificationChannel]:
    return list(db.scalars(select(NotificationChannel).where(NotificationChannel.user_id == user.id)
                           .order_by(NotificationChannel.created_at)))


def add(db: Session, user: User, kind: str, target: str = "", secret: str = "", label: str = "",
        managed: bool = False) -> NotificationChannel | None:
    """None : la limite est atteinte. Le même salon ou la même conversation n'est jamais ajouté deux fois."""
    rows = mine(db, user)
    c = next((r for r in rows if r.kind == kind and r.target == target), None)
    if c is None:
        if len(rows) >= MAX_PER_USER:
            return None
        c = NotificationChannel(user_id=user.id, kind=kind, target=target, label=label[:80], managed=managed,
                                only_away=kind == "email")
        db.add(c)
    c.secret, c.problem = seal(secret, user.id) if secret else "", None
    db.commit()
    return c


async def test(c: NotificationChannel, user: User) -> bool:
    """Envoie un essai, et note si ce canal ne marche plus. L'appelant enregistre."""
    try:
        if c.kind == "email":
            return await emails.send("notify_test", user.email, user.locale, user.name, link=emails.url("/app#/account"))
        secret = unseal(c.secret, c.user_id) if c.secret else ""
        if secret is None:
            c.problem = "gone"
            return False
        await send_discord(c.kind, c.target, secret, discord_message("test", "", "", user.locale))
        c.problem = None
        return True
    except (DiscordError, httpx.HTTPError) as e:
        log.warning("essai %s : %s", c.kind, e if isinstance(e, DiscordError) else type(e).__name__)
        if isinstance(e, DiscordError) and e.gone:
            c.problem = "gone"
        return False


# ------------------------------------------------------------------ envoi
@dataclass
class _Job:
    channel_id: str
    user_id: str
    kind: str
    target: str
    secret: str
    email: str
    name: str
    locale: str | None


def device_name(device: Device) -> str:
    """Le nom vient du propriétaire et peut arriver chez un aidant invité : reconnaissable, mais jamais un lien."""
    return " ".join(re.sub(r"[/@\\]|(?<=\w)\.(?=\w)", " ", device.label).split()) or "PC"


def _within(key: str, limit: int, window_s: int) -> bool:
    try:
        limiter.check(key, limit=limit, window_s=window_s)
        return True
    except HTTPException:
        return False


async def _send(job: _Job, event: str, device_name: str, link: str) -> None:
    if job.kind == "email":
        await emails.send(f"notify_{event}", job.email, job.locale, job.name, device=device_name, link=link)
        return
    try:
        secret = unseal(job.secret, job.user_id) if job.secret else ""
        if secret is None:
            raise DiscordError(0, gone=True)
        await send_discord(job.kind, job.target, secret, discord_message(event, device_name, link, job.locale))
    except DiscordError as e:
        log.warning("%s", e)
        if e.gone:                  # Discord demande de ne plus écrire à une adresse disparue
            with session_scope() as db:
                c = db.get(NotificationChannel, job.channel_id)
                if c is not None:
                    c.problem = "gone"
                    db.commit()


async def _send_all(jobs: list[_Job], event: str, device_name: str, link: str) -> None:
    for r in await asyncio.gather(*(_send(j, event, device_name, link) for j in jobs), return_exceptions=True):
        if isinstance(r, Exception):        # jamais d'échec pour la personne aidée à cause d'une notification
            log.warning("notification : %s", type(r).__name__)


_running: set[asyncio.Task] = set()


def notify(db: Session, device: Device, event: str, path: str, tag: str) -> None:
    """Prévient chaque aidant de l'ordinateur, partout où il l'a demandé, sans faire attendre l'ordinateur."""
    push.notify(db, device, event, path, tag)
    rows = db.execute(select(NotificationChannel, User).join(User, User.id == NotificationChannel.user_id).where(
        NotificationChannel.user_id.in_(helper_ids(db, device)), NotificationChannel.problem.is_(None))).all()
    jobs = []
    for c, user in rows:
        if event not in c.events.split(",") or (c.only_away and hub.is_watching(user.id)):
            continue
        family = "email" if c.kind == "email" else "discord"
        if family == "email" and not mailer.configured():
            continue
        if not _within(f"channel:{c.id}:{device.id}:{event}", *LIMITS[family][event]):
            continue
        if family == "email" and not _within(f"channel-mail:{user.id}", EMAILS_PER_DAY, 86400):
            continue
        jobs.append(_Job(c.id, user.id, c.kind, c.target, c.secret, user.email, user.name, user.locale))
    if jobs:
        _start(_send_all(jobs, event, device_name(device), emails.url(path)))


def notify_admins(db: Session, event: str, amount: str = "") -> None:
    """Prévient les administrateurs du service : e-mail, et là où ils ont choisi de recevoir les alertes (appareils,
    Discord). Le message ne nomme aucun client."""
    admins = [u for u in db.scalars(select(User)) if get_settings().is_admin(u.email)]
    if not admins:
        return
    path = "/app#/admin"
    push.notify_users(db, [u.id for u in admins], event, amount, path, event)
    jobs = []
    for u in admins:
        if mailer.configured():
            jobs.append(_Job("", u.id, "email", "", "", u.email, u.name, u.locale))
        jobs += [_Job(c.id, u.id, c.kind, c.target, c.secret, u.email, u.name, u.locale) for c in mine(db, u)
                 if c.kind != "email" and not c.problem and "alert" in c.events.split(",")]
    if jobs:
        _start(_send_all(jobs, event, amount, emails.url(path)))


def _start(coro) -> None:
    task = asyncio.create_task(coro)
    _running.add(task)
    task.add_done_callback(_running.discard)
