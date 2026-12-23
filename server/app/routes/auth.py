from fastapi import APIRouter, Depends, Request, Response
from fastapi import HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .. import push
from ..config import get_settings
from ..db import get_db
from ..models import AuthSession, User
from ..security import SESSION_COOKIE, client_ip, create_session, current_user, limiter, sha256, verify_password

router = APIRouter(prefix="/api", tags=["auth"])


class LoginIn(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=256)


def user_out(u: User) -> dict:
    from ..compliance import LEGAL_VERSION
    return {"id": u.id, "email": u.email, "name": u.name, "admin": get_settings().is_admin(u.email), "locale": u.locale,
            "legal_version": LEGAL_VERSION, "terms_ok": u.terms_version == LEGAL_VERSION,
            "has_password": bool(u.password_hash)}


@router.post("/auth/login")
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    ip = client_ip(request)
    limiter.check(f"login:{ip}", limit=10, window_s=300)
    # par compte aussi, quelle que soit l'adresse IP (attaque répartie sur beaucoup d'adresses) : 10 essais en
    # 5 minutes, et 50 par jour au plus
    account = body.email.strip().lower()
    limiter.check(f"login:{account}", limit=10, window_s=300)
    limiter.check(f"login-day:{account}", limit=50, window_s=86400)
    user = db.scalar(select(User).where(func.lower(User.email) == body.email.lower().strip()))
    if not verify_password(user.password_hash if user else None, body.password):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "E-mail ou mot de passe incorrect")
    token = create_session(db, user, request.headers.get("user-agent", ""))
    s = get_settings()
    response.set_cookie(SESSION_COOKIE, token, httponly=True, secure=s.cookie_secure, samesite="strict",
                        max_age=s.session_days * 86400, path="/")
    return user_out(user)


@router.post("/auth/logout")
async def logout(request: Request, response: Response, db: Session = Depends(get_db),
                 user: User = Depends(current_user)):
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        db.execute(delete(AuthSession).where(AuthSession.token_hash == sha256(token)))
        push.forget_session(db, sha256(token))      # valide aussi la fermeture de la session
        from ..realtime import hub
        await hub.close_dashboards(user.id, sha256(token))   # et le temps réel ouvert avec cette session
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@router.get("/me")
def me(user: User = Depends(current_user)):
    return user_out(user)


class LocaleIn(BaseModel):
    locale: str = Field(max_length=8)


@router.put("/me/locale")
def set_locale(body: LocaleIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    from ..i18n import normalize_locale
    loc = normalize_locale(body.locale)
    if loc is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Langue non prise en charge")
    user.locale = loc
    db.merge(user)
    db.commit()
    return user_out(user)
