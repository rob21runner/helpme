"""Mot de passe : le changer depuis son compte, ou en recevoir un nouveau par e-mail s'il est oublié.

- Changer : il faut le mot de passe actuel. Les autres sessions sont fermées (un éventuel intrus est déconnecté).
- Oublié : un lien à usage unique, valable une heure, est envoyé à l'adresse du compte. La réponse est la même que
  l'adresse existe ou non (rien n'indique qui a un compte). Seule l'empreinte du lien est gardée.
- Dans tous les cas, un e-mail prévient que le mot de passe a changé."""
import logging
import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .. import emails
from ..config import get_settings
from ..db import get_db
from ..models import AuthSession, PasswordReset, PushSubscription, User, aware, now
from ..security import SESSION_COOKIE, client_ip, current_user, hash_password, limiter, sha256, verify_password
from .registration import clean_email, start_session

log = logging.getLogger("helpme.password")
router = APIRouter(prefix="/api", tags=["password"])
RESET_TTL = timedelta(hours=1)


async def _end_other_sessions(db: Session, user: User, keep_hash: str | None) -> None:
    """Ferme toutes les sessions du compte sauf `keep_hash` (et leurs connexions temps réel)."""
    from ..realtime import hub
    hashes = db.scalars(select(AuthSession.token_hash).where(AuthSession.user_id == user.id)).all()
    db.execute(delete(AuthSession).where(AuthSession.user_id == user.id, AuthSession.token_hash != (keep_hash or "")))
    # et tous les autres appareils prévenus, même ceux dont la session était déjà expirée
    db.execute(delete(PushSubscription).where(PushSubscription.user_id == user.id,
                                              PushSubscription.session_hash != (keep_hash or "")))
    db.commit()
    for h in hashes:
        if h != keep_hash:
            await hub.close_dashboards(user.id, h)


async def _notify_changed(user: User) -> None:
    await emails.send("password_changed", user.email, user.locale, user.name, link=emails.url("/login#/forgot"))


# ------------------------------------------------------------------ changer
class ChangeIn(BaseModel):
    current: str = Field(max_length=256)
    new: str = Field(min_length=10, max_length=256)


@router.put("/me/password")
async def change_password(body: ChangeIn, request: Request, user: User = Depends(current_user),
                          db: Session = Depends(get_db)):
    limiter.check(f"pwchange:{user.id}", limit=5, window_s=900)
    if not user.password_hash:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            "Ce compte n'a pas de mot de passe : utilisez « Mot de passe oublié » pour en créer un")
    if not verify_password(user.password_hash, body.current):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Mot de passe actuel incorrect")
    if body.new == body.current:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Choisissez un mot de passe différent de l'actuel")
    user.password_hash = hash_password(body.new)
    db.execute(delete(PasswordReset).where(PasswordReset.user_id == user.id))
    db.commit()
    token = request.cookies.get(SESSION_COOKIE)
    await _end_other_sessions(db, user, sha256(token) if token else None)
    log.info("mot de passe changé (%s)", user.id)
    await _notify_changed(user)
    return {"ok": True}


# ------------------------------------------------------------------ oublié
class ForgotIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)


@router.post("/auth/password/forgot", status_code=202)
async def forgot_password(body: ForgotIn, request: Request, db: Session = Depends(get_db)):
    limiter.check(f"forgot:{client_ip(request)}", limit=5, window_s=900)
    email = clean_email(body.email)
    limiter.check(f"forgot:{email}", limit=3, window_s=3600)
    db.execute(delete(PasswordReset).where(PasswordReset.expires_at < now()))
    user = db.scalar(select(User).where(func.lower(User.email) == email))
    if user is not None:
        token = secrets.token_urlsafe(32)
        db.execute(delete(PasswordReset).where(PasswordReset.user_id == user.id))     # un seul lien valable à la fois
        db.add(PasswordReset(token_hash=sha256(token), user_id=user.id, expires_at=now() + RESET_TTL))
        db.commit()
        s = get_settings()
        link = f"{s.public_url.rstrip('/')}/login#/reset/{token}"
        sent = await emails.send("password_reset", user.email, user.locale, user.name, link=link)
        if not sent and not s.cookie_secure:      # développement local, sans SMTP : le lien est dans le journal
            log.warning("SMTP non configuré. Lien de nouveau mot de passe pour %s : %s", user.email, link)
    else:
        db.commit()
        hash_password(secrets.token_urlsafe(8))   # même durée de réponse, que le compte existe ou non
    return {"sent": True}


class ResetIn(BaseModel):
    token: str = Field(min_length=10, max_length=100)
    password: str = Field(min_length=10, max_length=256)


@router.post("/auth/password/reset")
async def reset_password(body: ResetIn, request: Request, response: Response, db: Session = Depends(get_db)):
    limiter.check(f"reset:{client_ip(request)}", limit=10, window_s=900)
    r = db.get(PasswordReset, sha256(body.token))
    if r is None or aware(r.expires_at) < now():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Ce lien n'est plus valable. Demandez-en un nouveau.")
    claimed = db.execute(delete(PasswordReset).where(PasswordReset.token_hash == r.token_hash)).rowcount
    if not claimed:                                 # ouvert deux fois en même temps : un seul usage
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Ce lien n'est plus valable. Demandez-en un nouveau.")
    user = db.get(User, r.user_id)
    user.password_hash = hash_password(body.password)
    db.commit()
    await _end_other_sessions(db, user, None)       # toutes les sessions, y compris celle d'un intrus
    log.info("mot de passe réinitialisé par e-mail (%s)", user.id)
    await _notify_changed(user)
    start_session(db, user, request, response)
    return {"go": "/app"}
