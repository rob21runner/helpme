"""Mots de passe, jetons, sessions, authentification des appareils et limitation de débit."""
import hashlib
import ipaddress
import secrets
import time
from collections import defaultdict, deque
from datetime import timedelta

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Depends, HTTPException, Request, WebSocket, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db
from .models import AuthSession, Device, User, aware, now

SESSION_COOKIE = "hm_session"
CSRF_HEADER = "x-helpme"          # requis sur toute requête du dashboard qui modifie des données
_ph = PasswordHasher()
_DUMMY_HASH = _ph.hash("timing-equalizer")

# Alphabet sans caractères ambigus (0/O, 1/I/L) : lisible au téléphone pour un grand-parent
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    """Un compte sans mot de passe ne s'ouvre jamais par mot de passe ;
    le calcul a lieu quand même, pour ne pas révéler par le temps de réponse si le compte existe."""
    try:
        ok = _ph.verify(password_hash or _DUMMY_HASH, password)
    except (VerificationError, InvalidHashError):
        return False
    return ok and bool(password_hash)


def new_device_token() -> str:
    return "hmd_" + secrets.token_urlsafe(32)


def new_session_token() -> str:
    return "hms_" + secrets.token_urlsafe(32)


def new_enrollment_code() -> str:
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


def normalize_code(code: str) -> str:
    raw = "".join(c for c in code.upper() if c.isalnum())
    return f"{raw[:4]}-{raw[4:]}" if len(raw) == 8 else raw


# ------------------------------------------------------------------ limitation de débit (mémoire)
class RateLimiter:
    def __init__(self):
        self._hits: dict[str, deque] = defaultdict(deque)
        self._expires: dict[str, float] = {}
        self._next_sweep = 0.0

    def _sweep(self, t: float) -> None:
        """Oublie les compteurs périmés : sans cela, chaque adresse IP vue occuperait la mémoire pour toujours."""
        if t < self._next_sweep:
            return
        self._next_sweep = t + 300
        for key in [k for k, end in list(self._expires.items()) if end < t]:
            self._expires.pop(key, None)
            self._hits.pop(key, None)

    def check(self, key: str, limit: int, window_s: float) -> None:
        t = time.monotonic()
        self._sweep(t)
        self._expires[key] = max(self._expires.get(key, 0.0), t + window_s)
        q = self._hits[key]
        while q and t - q[0] > window_s:
            q.popleft()
        if len(q) >= limit:
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Trop de tentatives, réessayez plus tard.")
        q.append(t)

    def reset(self) -> None:
        self._hits.clear()
        self._expires.clear()


limiter = RateLimiter()


# Adresses des serveurs de Cloudflare (https://www.cloudflare.com/ips/).
_CLOUDFLARE = [ipaddress.ip_network(n) for n in (
    "173.245.48.0/20 103.21.244.0/22 103.22.200.0/22 103.31.4.0/22 141.101.64.0/18 108.162.192.0/18 "
    "190.93.240.0/20 188.114.96.0/20 197.234.240.0/22 198.41.128.0/17 162.158.0.0/15 104.16.0.0/13 "
    "104.24.0.0/14 172.64.0.0/13 131.0.72.0/22 2400:cb00::/32 2606:4700::/32 2803:f800::/32 2405:b500::/32 "
    "2405:8100::/32 2a06:98c0::/29 2c0f:f248::/32").split()]


def client_ip(request: Request) -> str:
    """Adresse du visiteur. Derrière Cloudflare, l'adresse vue est celle de Cloudflare, commune à tous : les limites
    de tentatives bloqueraient tout le monde à la fois. L'en-tête n'est cru que s'il vient bien de Cloudflare."""
    host = request.client.host if request.client else "?"
    try:
        peer = ipaddress.ip_address(host)
        if any(peer in net for net in _CLOUDFLARE):
            return str(ipaddress.ip_address(request.headers.get("cf-connecting-ip", host).strip()))
    except ValueError:
        pass
    return host


# ------------------------------------------------------------------ sessions (dashboard)
def create_session(db: Session, user: User, user_agent: str) -> str:
    token = new_session_token()
    db.add(AuthSession(
        token_hash=sha256(token), user_id=user.id, user_agent=user_agent[:255],
        expires_at=now() + timedelta(days=get_settings().session_days),
    ))
    db.commit()
    return token


def _user_from_session_token(db: Session, token: str | None) -> User | None:
    if not token:
        return None
    sess = db.get(AuthSession, sha256(token))
    if sess is None or aware(sess.expires_at) < now():
        return None
    return sess.user


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    user = _user_from_session_token(db, request.cookies.get(SESSION_COOKIE))
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Non connecté")
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get(CSRF_HEADER) != "1":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "En-tête anti-CSRF manquant")
    return user


def websocket_user(ws: WebSocket, db: Session) -> User | None:
    origin = ws.headers.get("origin")
    if origin and origin.rstrip("/") != _origin_of(ws):
        return None
    return _user_from_session_token(db, ws.cookies.get(SESSION_COOKIE))


def _origin_of(ws: WebSocket) -> str:
    scheme = "https" if ws.url.scheme == "wss" else "http"
    return f"{scheme}://{ws.headers.get('host', '')}"


# ------------------------------------------------------------------ appareils (agent)
def _bearer(header: str | None) -> str | None:
    if header and header.lower().startswith("bearer "):
        return header[7:].strip()
    return None


def device_from_token(db: Session, token: str | None) -> Device | None:
    if not token:
        return None
    dev = db.scalar(select(Device).where(Device.token_hash == sha256(token)))
    if dev is None or dev.revoked_at is not None:
        return None
    return dev


def current_device(request: Request, db: Session = Depends(get_db)) -> Device:
    dev = device_from_token(db, _bearer(request.headers.get("authorization")))
    if dev is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Appareil inconnu ou révoqué")
    return dev


def websocket_device(ws: WebSocket, db: Session) -> Device | None:
    return device_from_token(db, _bearer(ws.headers.get("authorization")))
