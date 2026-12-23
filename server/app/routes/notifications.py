"""Autres notifications d'un aidant : e-mail et Discord. Chacun ne voit et ne règle que les siennes."""
import hmac
import logging
import secrets
from datetime import timedelta

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import channels, mailer
from ..config import get_settings
from ..db import get_db
from ..models import NotificationChannel, OAuthState, User, aware, now
from ..security import client_ip, current_user, limiter, sha256

log = logging.getLogger("helpme.channels")
router = APIRouter(prefix="/api/notifications", tags=["notifications"])
COOKIE, COOKIE_PATH = "hm_discord", "/api/notifications/discord/"
STATE_TTL = timedelta(minutes=10)
FULL = "Vous avez atteint le nombre maximal de canaux."


def _out(c: NotificationChannel) -> dict:
    return {"id": c.id, "kind": c.kind, "label": c.label, "events": [e for e in c.events.split(",") if e],
            "only_away": c.only_away, "problem": c.problem}


def _own(db: Session, user: User, channel_id: str) -> NotificationChannel:
    c = db.get(NotificationChannel, channel_id)
    if c is None or c.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Canal introuvable")
    return c


@router.get("")
def list_channels(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return {
            "email": mailer.configured(), "discord": {"connect": channels.can_connect(), "dm": channels.can_dm()},
            "channels": [_out(c) for c in channels.mine(db, user)]}


@router.post("/email", status_code=201)
def add_email(user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Toujours l'adresse du compte, déjà confirmée : impossible d'écrire à quelqu'un d'autre."""
    if not mailer.configured():
        raise HTTPException(status.HTTP_409_CONFLICT, "L'envoi d'e-mails n'est pas réglé sur ce serveur.")
    c = channels.add(db, user, "email")
    if c is None:
        raise HTTPException(status.HTTP_409_CONFLICT, FULL)
    return _out(c)


class WebhookIn(BaseModel):
    url: str = Field(max_length=300)


@router.post("/discord", status_code=201)
async def add_webhook(body: WebhookIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    limiter.check(f"channel-add:{user.id}", limit=10, window_s=600)
    m = channels.WEBHOOK_URL.fullmatch(body.url.strip())
    if m is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Cette adresse n'est pas celle d'un webhook Discord.")
    target, secret = m.groups()                 # l'adresse d'envoi est toujours reconstruite, jamais celle reçue
    try:
        name = await channels.webhook_name(target, secret)
    except httpx.HTTPError:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Discord ne répond pas. Réessayez dans un moment.") from None
    if name is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Discord ne connaît pas ce webhook. Copiez son adresse à nouveau.")
    c = channels.add(db, user, "discord_channel", target, secret, name)
    if c is None:
        raise HTTPException(status.HTTP_409_CONFLICT, FULL)
    await channels.test(c, user)
    db.commit()
    return _out(c)


# ------------------------------------------------------------------ choisir un salon ou un message privé sur Discord
@router.get("/discord/start")
def discord_start(to: str = "channel", user: User = Depends(current_user), db: Session = Depends(get_db)):
    dm = to == "dm"
    if not (channels.can_dm() if dm else channels.can_connect()):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Connexion non proposée")
    limiter.check(f"channel-add:{user.id}", limit=10, window_s=600)
    state = secrets.token_urlsafe(32)
    db.add(OAuthState(state_hash=sha256(state), provider="discord_dm" if dm else "discord", go=user.id,
                      expires_at=now() + STATE_TTL))
    db.commit()
    r = RedirectResponse(channels.authorize_url(state, dm), status.HTTP_303_SEE_OTHER)
    r.set_cookie(COOKIE, state, httponly=True, max_age=int(STATE_TTL.total_seconds()), path=COOKIE_PATH, samesite="lax",
                 secure=get_settings().cookie_secure)
    return r


def _back(result: str) -> RedirectResponse:
    r = RedirectResponse(f"/app?discord={result}#/account", status.HTTP_303_SEE_OTHER)
    r.delete_cookie(COOKIE, path=COOKIE_PATH)
    return r


@router.get("/discord/callback")
async def discord_callback(request: Request, state: str = "", code: str = "", error: str = "", db: Session = Depends(get_db)):
    """Le cookie de session, réservé à notre site, n'accompagne pas ce retour : la personne est reconnue par la demande
    qu'elle vient de faire (à usage unique, liée à ce navigateur par un cookie)."""
    limiter.check(f"discord-cb:{client_ip(request)}", limit=30, window_s=600)
    cookie = request.cookies.get(COOKIE, "")
    if not state or not cookie or not hmac.compare_digest(state.encode(), cookie.encode()):
        return _back("failed")
    st = db.get(OAuthState, sha256(state))
    if st is None or st.provider not in ("discord", "discord_dm") or aware(st.expires_at) < now():
        return _back("failed")
    dm, user = st.provider == "discord_dm", db.get(User, st.go)
    db.delete(st)
    db.commit()
    if error or not code:
        return _back("cancelled")
    if user is None:
        return _back("failed")
    try:
        tokens = await channels.exchange(code)
        if dm:
            try:
                target, label = await channels.open_dm(tokens["access_token"])
            except channels.DiscordError:
                return _back("refused")
            secret = ""
        else:
            target, secret, label = str(tokens["webhook"]["id"]), str(tokens["webhook"]["token"]), ""
    except (channels.DiscordError, httpx.HTTPError, KeyError, TypeError) as e:
        log.warning("Discord : %s", e if isinstance(e, channels.DiscordError) else type(e).__name__)
        return _back("failed")
    c = channels.add(db, user, "discord_dm" if dm else "discord_channel", target, secret, label, managed=not dm)
    if c is None:
        return _back("full")
    if not await channels.test(c, user) and dm:         # Discord refuse que notre bot écrive à cette personne
        db.delete(c)
        db.commit()
        return _back("refused")
    db.commit()
    return _back("ok")


# ------------------------------------------------------------------ régler, essayer, retirer
class ChannelIn(BaseModel):
    events: list[str] = Field(max_length=10)
    only_away: bool
    label: str | None = Field(default=None, max_length=80)


@router.patch("/{channel_id}")
def edit(channel_id: str, body: ChannelIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    c = _own(db, user, channel_id)
    events = [e for e in channels.EVENTS if e in body.events]
    if not events:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Choisissez au moins une notification, ou retirez ce canal.")
    c.events, c.only_away = ",".join(events), body.only_away
    if body.label is not None:
        c.label = " ".join(body.label.split())
    db.commit()
    return _out(c)


@router.post("/{channel_id}/test")
async def send_test(channel_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    limiter.check(f"channel-test:{user.id}", limit=10, window_s=600)
    c = _own(db, user, channel_id)
    ok = await channels.test(c, user)
    db.commit()
    if not ok:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "L'essai n'est pas parti. Réessayez, ou retirez ce canal puis ajoutez-le à nouveau.")
    return _out(c)


@router.delete("/{channel_id}")
async def remove(channel_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    c = _own(db, user, channel_id)
    secret = channels.unseal(c.secret, c.user_id) if c.managed and c.secret else None
    target = c.target
    db.delete(c)
    db.commit()
    if secret:
        await channels.forget_webhook(target, secret)
    return {"ok": True}
