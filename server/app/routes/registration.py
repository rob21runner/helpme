"""Création de compte : premier compte du serveur, et adresse e-mail confirmée par un lien (invitation d'un aidant)."""
import logging
import re
import secrets
from datetime import timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .. import emails, setup
from ..compliance import LEGAL_VERSION
from ..config import get_settings
from ..db import get_db
from ..models import OAuthState, PendingSignup, User, aware, now
from ..security import CSRF_HEADER, SESSION_COOKIE, client_ip, create_session, limiter, sha256

log = logging.getLogger("helpme.registration")
router = APIRouter(prefix="/api", tags=["signup"])

SIGNUP_TTL = timedelta(hours=24)
INVITE_RE = re.compile(r"^[\w-]{10,100}$")


# ------------------------------------------------------------------ outils
def clean_email(raw: str) -> str:
    email = raw.strip().lower()
    local, _, domain = email.partition("@")
    if not local or "." not in domain or " " in email or len(email) > 254:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Adresse e-mail invalide")
    return email


def invite_page(token: str) -> str:
    """Page où reprendre une invitation : jamais une adresse fournie telle quelle (pas de redirection ouverte)."""
    return f"/login#/invite/{token}" if INVITE_RE.match(token) else "/app"


def start_session(db: Session, user: User, request: Request, response: Response) -> None:
    s = get_settings()
    token = create_session(db, user, request.headers.get("user-agent", ""))
    response.set_cookie(SESSION_COOKIE, token, httponly=True, secure=s.cookie_secure, samesite="strict",
                        max_age=s.session_days * 86400, path="/")


def _user_by_email(db: Session, email: str) -> User | None:
    return db.scalar(select(User).where(func.lower(User.email) == email))


def _purge(db: Session) -> None:
    db.execute(delete(PendingSignup).where(PendingSignup.expires_at < now()))
    db.execute(delete(OAuthState).where(OAuthState.expires_at < now()))      # aussi fait par compliance.purge


async def _send_confirmation(email: str, name: str, token: str, locale: str | None = None) -> None:
    s = get_settings()
    link = f"{s.public_url.rstrip('/')}/login#/verify/{token}"
    if await emails.send("verify", email, locale, name, link=link):
        return
    if not s.cookie_secure:      # développement local, sans SMTP : le lien est dans le journal du serveur
        log.warning("SMTP non configuré. Lien de confirmation pour %s : %s", email, link)


async def _send_already_registered(email: str, locale: str | None) -> None:
    await emails.send("already_registered", email, locale, link=emails.url("/login"))


async def _pending(db: Session, *, email: str, name: str, password_hash: str = "",
                   locale: str | None = None, terms: bool = False, go: str = "") -> None:
    token = secrets.token_urlsafe(32)
    db.add(PendingSignup(token_hash=sha256(token), email=email, name=name[:80] or email.split("@")[0][:80],
                         password_hash=password_hash, locale=locale,
                         terms_version=LEGAL_VERSION if terms else None, go=go, expires_at=now() + SIGNUP_TTL))
    db.commit()
    await _send_confirmation(email, name, token, locale)


# ------------------------------------------------------------------ premier compte
class SetupIn(BaseModel):
    code: str = Field(min_length=1, max_length=20)
    name: str = Field(min_length=1, max_length=80)
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=10, max_length=256)


@router.post("/auth/setup", status_code=201)
def first_account(body: SetupIn, request: Request, response: Response, db: Session = Depends(get_db)):
    """Premier compte du serveur, avec le code écrit dans son journal (voir app/setup.py)."""
    if not setup.pending():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Ce serveur est déjà configuré")
    if request.headers.get(CSRF_HEADER) != "1":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "En-tête anti-CSRF manquant")
    limiter.check(f"setup:{client_ip(request)}", limit=10, window_s=600)
    limiter.check("setup", limit=60, window_s=3600)          # tous visiteurs confondus
    email = clean_email(body.email)
    origin = f"{request.url.scheme}://{request.headers.get('host', '')}"
    user = setup.finish(db, body.code, email, body.name.strip() or email.split("@")[0], body.password, origin)
    if user is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Code incorrect. Il est écrit dans le journal du serveur.")
    start_session(db, user, request, response)
    return {"go": "/app"}


@router.get("/auth/options")
def auth_options():
    """Ce que la page de connexion propose."""
    return {
        "setup": setup.pending(),
    }


# ------------------------------------------------------------------ adresse confirmée
class VerifyIn(BaseModel):
    token: str = Field(min_length=10, max_length=100)


@router.post("/auth/verify")
def verify(body: VerifyIn, request: Request, response: Response, tasks: BackgroundTasks, db: Session = Depends(get_db)):
    """Le lien de confirmation a été ouvert : le compte est créé et la personne connectée."""
    limiter.check(f"verify:{client_ip(request)}", limit=20, window_s=600)
    p = db.get(PendingSignup, sha256(body.token))
    if p is None or aware(p.expires_at) < now():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Ce lien n'est plus valable. Recommencez l'inscription.")
    email, go = p.email, p.go or "/app"
    taken = _user_by_email(db, email) is not None
    if taken:
        db.execute(delete(PendingSignup).where(PendingSignup.email == email))
        db.commit()
        raise HTTPException(status.HTTP_409_CONFLICT, "Un compte existe déjà avec cet e-mail : connectez-vous")
    user = User(email=email, name=p.name, password_hash=p.password_hash, locale=p.locale,
                terms_version=p.terms_version, terms_accepted_at=p.created_at if p.terms_version else None)
    db.add(user)
    db.flush()
    db.execute(delete(PendingSignup).where(PendingSignup.email == email))
    db.commit()
    log.info("compte créé après confirmation de l'adresse e-mail")
    tasks.add_task(emails.send, "welcome", user.email, user.locale, user.name, link=emails.url("/app"))
    start_session(db, user, request, response)
    return {"go": go}
