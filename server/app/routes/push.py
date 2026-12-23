"""Notifications sur l'appareil : le navigateur s'abonne, se désabonne, demande un essai."""
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .. import push
from ..db import get_db
from ..models import PushSubscription, User
from ..security import SESSION_COOKIE, current_user, limiter, sha256

router = APIRouter(prefix="/api/push", tags=["push"])


class EndpointIn(BaseModel):
    endpoint: str = Field(min_length=20, max_length=2000)


class Keys(BaseModel):
    p256dh: str = Field(max_length=120)
    auth: str = Field(max_length=40)


class SubscriptionIn(EndpointIn):
    keys: Keys
    locale: str | None = Field(default=None, max_length=16)


def _mine(db: Session, user: User, endpoint: str) -> PushSubscription | None:
    return db.scalar(select(PushSubscription).where(PushSubscription.endpoint == endpoint,
                                                    PushSubscription.user_id == user.id))


@router.get("/key")
def key(user: User = Depends(current_user)):
    return {"public_key": push.public_key()}


@router.post("/subscribe")
def subscribe(body: SubscriptionIn, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    limiter.check(f"push-sub:{user.id}", limit=60, window_s=3600)
    if not push.allowed_endpoint(body.endpoint) or not push.valid_keys(body.keys.p256dh, body.keys.auth):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Ce navigateur n'est pas pris en charge")
    push.subscribe(db, user, body.endpoint, body.keys.p256dh, body.keys.auth, body.locale,
                   sha256(request.cookies.get(SESSION_COOKIE, "")), request.headers.get("user-agent", ""))
    return {"ok": True}


@router.post("/unsubscribe")
def unsubscribe(body: EndpointIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    db.execute(delete(PushSubscription).where(PushSubscription.endpoint == body.endpoint,
                                              PushSubscription.user_id == user.id))
    db.commit()
    return {"ok": True}


@router.post("/test")
async def test(body: EndpointIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    limiter.check(f"push-test:{user.id}", limit=10, window_s=600)
    s = _mine(db, user, body.endpoint)
    if s is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Les notifications ne sont pas activées sur cet appareil")
    msg = push.build("test", "", "/app#/account", "test", s.locale)
    code = (await push.deliver([(s.id, s.endpoint, s.p256dh, s.auth, msg)], push.TTL_S["test"]))[0]
    if not 200 <= code < 300:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Le service de notification n'a pas répondu. Réessayez.")
    return {"ok": True}
