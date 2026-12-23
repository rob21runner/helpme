"""Notifications sur l'appareil de l'aidant (Web Push), page fermée et téléphone verrouillé compris.

Le navigateur donne une adresse chez son fabricant (Apple, Google, Mozilla, Microsoft) ; on y dépose un message
chiffré de bout en bout pour ce navigateur (RFC 8291) et signé par notre clé (VAPID, RFC 8292). Le fabricant ne peut
pas le lire. Par prudence il ne contient ni texte de message, ni capture : seulement qui a besoin de quoi.
"""
import asyncio
import base64
import json
import logging
import os
import time
from datetime import timedelta
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import session_scope
from .i18n import DEFAULT, normalize_locale
from .models import Device, PushSubscription, User, now
from .sharing import helper_ids

log = logging.getLogger("helpme.push")
MAX_PER_USER = 10
GONE = (404, 410)
RETRY_S = 4                 # Google répond parfois « inconnu » à un abonnement créé une seconde plus tôt
UNUSED_DAYS = 365           # navigateur jamais revenu sur le tableau de bord depuis un an : oublié
TTL_S = {"help": 4 * 3600, "alert": 24 * 3600, "message": 24 * 3600, "test": 60,
         "relay_near": 24 * 3600, "relay_limit": 24 * 3600, "relay_total": 24 * 3600}      # à l'administrateur seul
# Seuls services acceptés : l'adresse vient du navigateur, le serveur ne doit pas pouvoir être envoyé ailleurs.
HOSTS = ("fcm.googleapis.com", "android.googleapis.com")
SUFFIXES = (".push.apple.com", ".push.services.mozilla.com", ".notify.windows.com")

TEXTS = {
    "fr": {"help": ("{name} demande de l'aide", "Touchez pour voir son écran."),
           "message": ("{name} vous a écrit", "Touchez pour lire le message."),
           "alert": ("{name} : alerte de sécurité", "Touchez pour voir l'alerte."),
           "test": ("Les notifications fonctionnent", "Vous serez prévenu ici, même quand Help Me. est fermé."),
           "relay_near": ("Relais : un aidant approche de sa limite du mois", "Touchez pour voir les chiffres."),
           "relay_limit": ("Relais : un aidant a atteint sa limite du mois", "Il garde les connexions directes. Touchez pour voir les chiffres."),
           "relay_total": ("Relais : {name} Go utilisés ce mois-ci", "Touchez pour voir les chiffres.")},
    "en": {"help": ("{name} needs help", "Tap to see the screen."),
           "message": ("{name} wrote to you", "Tap to read the message."),
           "alert": ("{name}: security alert", "Tap to see the alert."),
           "test": ("Notifications are working", "You'll be told here, even when Help Me. is closed."),
           "relay_near": ("Relay: a helper is close to this month's limit", "Tap to see the figures."),
           "relay_limit": ("Relay: a helper has reached this month's limit", "Direct connections still work. Tap to see the figures."),
           "relay_total": ("Relay: {name} GB used this month", "Tap to see the figures.")},
    "es": {"help": ("{name} pide ayuda", "Toca para ver su pantalla."),
           "message": ("{name} te ha escrito", "Toca para leer el mensaje."),
           "alert": ("{name}: alerta de seguridad", "Toca para ver la alerta."),
           "test": ("Las notificaciones funcionan", "Te avisaremos aquí, incluso con Help Me. cerrado."),
           "relay_near": ("Relé: un ayudante se acerca a su límite del mes", "Toca para ver las cifras."),
           "relay_limit": ("Relé: un ayudante ha alcanzado su límite del mes", "Conserva las conexiones directas. Toca para ver las cifras."),
           "relay_total": ("Relé: {name} GB usados este mes", "Toca para ver las cifras.")},
    "de": {"help": ("{name} braucht Hilfe", "Tippen, um den Bildschirm zu sehen."),
           "message": ("{name} hat Ihnen geschrieben", "Tippen, um die Nachricht zu lesen."),
           "alert": ("{name}: Sicherheitswarnung", "Tippen, um die Warnung zu sehen."),
           "test": ("Mitteilungen funktionieren", "Sie werden hier benachrichtigt, auch wenn Help Me. geschlossen ist."),
           "relay_near": ("Relay: Ein Helfer nähert sich seinem Monatslimit", "Tippen, um die Zahlen zu sehen."),
           "relay_limit": ("Relay: Ein Helfer hat sein Monatslimit erreicht", "Direkte Verbindungen bleiben möglich. Tippen, um die Zahlen zu sehen."),
           "relay_total": ("Relay: {name} GB in diesem Monat genutzt", "Tippen, um die Zahlen zu sehen.")},
    "it": {"help": ("{name} chiede aiuto", "Tocca per vedere lo schermo."),
           "message": ("{name} ti ha scritto", "Tocca per leggere il messaggio."),
           "alert": ("{name}: avviso di sicurezza", "Tocca per vedere l'avviso."),
           "test": ("Le notifiche funzionano", "Ti avviseremo qui, anche quando Help Me. è chiuso."),
           "relay_near": ("Relay: un assistente si avvicina al limite del mese", "Tocca per vedere i dati."),
           "relay_limit": ("Relay: un assistente ha raggiunto il limite del mese", "Le connessioni dirette restano attive. Tocca per vedere i dati."),
           "relay_total": ("Relay: {name} GB usati questo mese", "Tocca per vedere i dati.")},
    "pt": {"help": ("{name} pede ajuda", "Toque para ver o ecrã."),
           "message": ("{name} escreveu-lhe", "Toque para ler a mensagem."),
           "alert": ("{name}: alerta de segurança", "Toque para ver o alerta."),
           "test": ("As notificações funcionam", "Será avisado aqui, mesmo com o Help Me. fechado."),
           "relay_near": ("Relé: um ajudante aproxima-se do limite do mês", "Toque para ver os números."),
           "relay_limit": ("Relé: um ajudante atingiu o limite do mês", "As ligações diretas continuam a funcionar. Toque para ver os números."),
           "relay_total": ("Relé: {name} GB usados este mês", "Toque para ver os números.")},
}


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _point(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


# ------------------------------------------------------------------ clé du serveur
def vapid_key() -> ec.EllipticCurvePrivateKey:
    """Créée au premier usage dans le dossier des données (jamais dans le dépôt). La perdre n'est pas grave :
    les navigateurs se réabonnent à leur prochaine visite."""
    path = get_settings().data_dir / "push-key.pem"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        pem = ec.generate_private_key(ec.SECP256R1()).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, "wb") as f:
                f.write(pem)
    return serialization.load_pem_private_key(path.read_bytes(), None)


def public_key() -> str:
    return b64(_point(vapid_key().public_key()))


def authorization(endpoint: str) -> str:
    u = urlsplit(endpoint)
    key = vapid_key()
    contact = get_settings().public_url
    claims = {"aud": f"{u.scheme}://{u.netloc}", "exp": int(time.time()) + 12 * 3600,
              "sub": contact if contact.startswith("https://") else "mailto:helpme@localhost"}
    head = ".".join(b64(json.dumps(part, separators=(",", ":")).encode())
                    for part in ({"typ": "JWT", "alg": "ES256"}, claims))
    r, s = decode_dss_signature(key.sign(head.encode(), ec.ECDSA(hashes.SHA256())))
    return f"vapid t={head}.{b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}, k={b64(_point(key.public_key()))}"


# ------------------------------------------------------------------ chiffrement (RFC 8291, aes128gcm)
def _hkdf(salt: bytes, secret: bytes, info: bytes, length: int) -> bytes:
    return HKDF(hashes.SHA256(), length, salt, info).derive(secret)


def encrypt(payload: bytes, p256dh: str, auth: str, *, salt: bytes | None = None,
            sender: ec.EllipticCurvePrivateKey | None = None) -> bytes:
    """`salt` et `sender` : uniques à chaque envoi ; fixés seulement par les tests (exemple de la norme)."""
    salt = salt or os.urandom(16)
    sender = sender or ec.generate_private_key(ec.SECP256R1())
    receiver = unb64(p256dh)
    mine = _point(sender.public_key())
    shared = sender.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), receiver))
    ikm = _hkdf(unb64(auth), shared, b"WebPush: info\0" + receiver + mine, 32)
    key = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\0", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\0", 12)
    header = salt + (4096).to_bytes(4, "big") + bytes([len(mine)]) + mine
    return header + AESGCM(key).encrypt(nonce, payload + b"\x02", None)


# ------------------------------------------------------------------ abonnements
def allowed_endpoint(url: str) -> bool:
    try:
        u = urlsplit(url)
        port = u.port
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    return (u.scheme == "https" and port in (None, 443) and not u.username and not u.password
            and (host in HOSTS or host.endswith(SUFFIXES)))


def valid_keys(p256dh: str, auth: str) -> bool:
    try:
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64(p256dh))
        return len(unb64(p256dh)) == 65 and len(unb64(auth)) == 16
    except ValueError:
        return False


def subscribe(db: Session, user: User, endpoint: str, p256dh: str, auth: str, locale: str | None,
              session_hash: str, user_agent: str) -> PushSubscription:
    """Un navigateur = un abonnement, à celui qui vient de s'y connecter."""
    sub = db.scalar(select(PushSubscription).where(PushSubscription.endpoint == endpoint))
    if sub is None:
        sub = PushSubscription(endpoint=endpoint)
        db.add(sub)
    sub.user_id, sub.p256dh, sub.auth, sub.session_hash = user.id, p256dh, auth, session_hash
    sub.locale, sub.user_agent, sub.seen_at = normalize_locale(locale), user_agent[:255], now()
    db.flush()
    extra = db.scalars(select(PushSubscription).where(PushSubscription.user_id == user.id, PushSubscription.id != sub.id)
                       .order_by(PushSubscription.seen_at.desc()).offset(MAX_PER_USER - 1)).all()
    for old in extra:
        db.delete(old)
    db.commit()
    return sub


def forget_session(db: Session, session_hash: str) -> None:
    """Déconnexion : cet appareil ne reçoit plus rien."""
    db.execute(delete(PushSubscription).where(PushSubscription.session_hash == session_hash))
    db.commit()


def purge(db: Session) -> int:
    return db.execute(delete(PushSubscription).where(
        PushSubscription.seen_at < now() - timedelta(days=UNUSED_DAYS))).rowcount


# ------------------------------------------------------------------ envoi
def build(kind: str, name: str, url: str, tag: str, locale: str | None) -> bytes:
    title, body = TEXTS[normalize_locale(locale) or DEFAULT][kind]
    return json.dumps({"title": title.format(name=name), "body": body, "url": url, "tag": tag, "kind": kind},
                      ensure_ascii=False).encode()


async def post(client: httpx.AsyncClient, endpoint: str, p256dh: str, auth: str, payload: bytes, ttl: int) -> int:
    """Code HTTP du service de notification, 0 s'il est injoignable."""
    if not allowed_endpoint(endpoint):
        return 410
    host = urlsplit(endpoint).hostname
    try:
        r = await client.post(endpoint, content=encrypt(payload, p256dh, auth), headers={
            "Authorization": authorization(endpoint), "Content-Encoding": "aes128gcm",
            "Content-Type": "application/octet-stream", "TTL": str(ttl), "Urgency": "high"})
    except Exception as e:
        log.warning("Notification vers %s : %s", host, type(e).__name__)
        return 0
    if r.status_code >= 300 and r.status_code not in GONE:
        log.warning("Notification vers %s : HTTP %s", host, r.status_code)
    return r.status_code


def http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=10, follow_redirects=False)


async def deliver(targets: list[tuple[str, str, str, str, bytes]], ttl: int) -> list[int]:
    """targets : (id, endpoint, p256dh, auth, message). Oublie les abonnements que le navigateur a annulés."""
    async with http_client() as client:
        codes = await asyncio.gather(*(post(client, e, p, a, msg, ttl) for _, e, p, a, msg in targets))
        again = [i for i, code in enumerate(codes) if code in GONE]
        if again:                       # confirmé une seconde fois avant d'oublier un appareil
            await asyncio.sleep(RETRY_S)
            for i, code in zip(again, await asyncio.gather(*(post(client, *targets[i][1:], ttl) for i in again))):
                codes[i] = code
    gone = [t[0] for t, code in zip(targets, codes) if code in GONE]
    if gone:
        with session_scope() as db:
            db.execute(delete(PushSubscription).where(PushSubscription.id.in_(gone)))
            db.commit()
    return list(codes)


_running: set[asyncio.Task] = set()


async def _quietly(coro) -> None:
    try:
        await coro
    except Exception as e:      # jamais d'échec pour la personne aidée à cause d'une notification
        log.warning("Notifications : %s", type(e).__name__)


def notify(db: Session, device: Device, kind: str, url: str, tag: str) -> None:
    """Prévient chaque aidant de l'ordinateur, sans faire attendre celui-ci (envoi en arrière-plan)."""
    notify_users(db, helper_ids(db, device), kind, device.label, url, tag)


def notify_users(db: Session, user_ids: list[str], kind: str, name: str, url: str, tag: str) -> None:
    subs = db.scalars(select(PushSubscription).where(PushSubscription.user_id.in_(user_ids))).all()
    if not subs:
        return
    targets = [(s.id, s.endpoint, s.p256dh, s.auth, build(kind, name, url, tag, s.locale)) for s in subs]
    task = asyncio.create_task(_quietly(deliver(targets, TTL_S[kind])))
    _running.add(task)
    task.add_done_callback(_running.discard)
