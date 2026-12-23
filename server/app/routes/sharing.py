"""Partage d'un ordinateur : le propriétaire invite d'autres aidants par un lien à usage unique.

Le lien vaut 7 jours. La personne invitée se connecte, ou crée son compte depuis le lien (c'est la seule façon de
créer un compte sans passer par l'administrateur). Les aidants invités ont les mêmes outils que le propriétaire
(captures, messages, prise en main, réparations) ; seul le propriétaire renomme, supprime ou gère le partage.
"""
import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..models import DeviceInvite, DeviceMember, User, aware, now
from ..security import client_ip, current_user, hash_password, limiter, sha256
from ..sharing import accessible_device, is_member, to_helpers
from .auth import user_out
from .devices import device_out, iso

router = APIRouter(prefix="/api", tags=["sharing"])

INVITE_DAYS = 7
MAX_HELPERS = 10


def member_rows(db: Session, device) -> list[dict]:
    rows = [{"user_id": device.owner_id, "name": device.owner.name, "email": device.owner.email,
             "role": "owner", "since": iso(device.created_at)}]
    for m in db.scalars(select(DeviceMember).where(DeviceMember.device_id == device.id)
                        .order_by(DeviceMember.created_at)):
        rows.append({"user_id": m.user_id, "name": m.user.name, "email": m.user.email, "role": "helper",
                     "since": iso(m.created_at)})
    return rows


@router.get("/devices/{device_id}/members")
def list_members(device_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    d = accessible_device(db, user, device_id)
    out = {"members": member_rows(db, d), "is_owner": d.owner_id == user.id, "invites": []}
    if d.owner_id == user.id:
        q = select(DeviceInvite).where(DeviceInvite.device_id == d.id, DeviceInvite.used_at.is_(None),
                                       DeviceInvite.expires_at > now()).order_by(DeviceInvite.created_at)
        out["invites"] = [{"id": i.id, "note": i.note, "expires_at": iso(i.expires_at)} for i in db.scalars(q)]
    return out


class InviteIn(BaseModel):
    note: str = Field(default="", max_length=80)


@router.post("/devices/{device_id}/invites", status_code=201)
def create_invite(device_id: str, body: InviteIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    d = accessible_device(db, user, device_id, owner_only=True)
    limiter.check(f"invite:{user.id}", limit=20, window_s=3600)
    if db.query(DeviceMember).filter(DeviceMember.device_id == d.id).count() + 1 >= MAX_HELPERS:
        raise HTTPException(status.HTTP_409_CONFLICT, "Nombre maximal d'aidants atteint")
    token = secrets.token_urlsafe(24)
    inv = DeviceInvite(device_id=d.id, token_hash=sha256(token), note=body.note.strip(), created_by=user.id,
                       expires_at=now() + timedelta(days=INVITE_DAYS))
    db.add(inv)
    db.commit()
    path = f"/#/invite/{token}"
    return {"id": inv.id, "path": path, "url": f"{get_settings().public_url}{path}", "expires_at": iso(inv.expires_at)}


@router.delete("/invites/{invite_id}")
def cancel_invite(invite_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    inv = db.get(DeviceInvite, invite_id)
    if inv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invitation introuvable")
    accessible_device(db, user, inv.device_id, owner_only=True)
    db.delete(inv)
    db.commit()
    return {"ok": True}


@router.delete("/devices/{device_id}/members/{user_id}")
async def remove_member(device_id: str, user_id: str, user: User = Depends(current_user),
                        db: Session = Depends(get_db)):
    """Le propriétaire retire un aidant ; un aidant peut se retirer lui-même."""
    d = accessible_device(db, user, device_id, owner_only=user_id != user.id)
    m = db.get(DeviceMember, (d.id, user_id))
    if m is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Aidant introuvable")
    db.delete(m)
    db.commit()
    from ..control import control
    from ..realtime import hub
    await control.end_for_user(user_id, d.id)           # une prise de contrôle en cours s'arrête aussi
    await hub.to_user(user_id, {"type": "device.removed", "device_id": d.id})
    await to_helpers(db, d, {"type": "device.update", "device": device_out(d, db)})
    return {"ok": True}


# ------------------------------------------------------------------ côté invité
def _valid_invite(db: Session, token: str) -> DeviceInvite:
    inv = db.scalar(select(DeviceInvite).where(DeviceInvite.token_hash == sha256(token)))
    if (inv is None or inv.used_at is not None or aware(inv.expires_at) < now()
            or inv.device is None or inv.device.revoked_at is not None):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invitation invalide ou expirée")
    return inv


@router.get("/invites/{token}")
def invite_info(token: str, request: Request, db: Session = Depends(get_db)):
    limiter.check(f"invite-info:{client_ip(request)}", limit=30, window_s=300)
    inv = _valid_invite(db, token)
    return {"device_label": inv.device.label, "inviter": inv.creator.name, "expires_at": iso(inv.expires_at)}


async def _join(db: Session, inv: DeviceInvite, user: User) -> dict:
    d = inv.device
    # lien à usage unique, même ouvert deux fois en même temps : une seule mise à jour conditionnelle réussit
    claimed = db.execute(update(DeviceInvite).where(DeviceInvite.token_hash == inv.token_hash,
                                                    DeviceInvite.used_at.is_(None))
                         .values(used_at=now(), used_by=user.id))
    if claimed.rowcount != 1:
        db.rollback()
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invitation invalide ou expirée")
    if not is_member(db, user, d):
        db.add(DeviceMember(device_id=d.id, user_id=user.id, added_by=inv.created_by))
    db.commit()
    await to_helpers(db, d, {"type": "device.update", "device": device_out(d, db)})
    return {"device_id": d.id, "user": user_out(user)}


@router.post("/invites/{token}/accept")
async def accept_invite(token: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return await _join(db, _valid_invite(db, token), user)


class RegisterIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=10, max_length=256)
    locale: str | None = Field(default=None, max_length=8)
    accept_terms: bool = False     # CGU et politique de confidentialité, case cochée par la personne


@router.post("/invites/{token}/register", status_code=202)
async def register_with_invite(token: str, body: RegisterIn, request: Request, db: Session = Depends(get_db)):
    """Inscription depuis un lien d'invitation. L'adresse est d'abord confirmée par e-mail : sans cela, n'importe qui
    pourrait créer un compte au nom d'une adresse qui n'est pas la sienne (celle d'un administrateur, par exemple).
    L'invitation est acceptée une fois le lien ouvert. La réponse est la même que l'adresse soit déjà inscrite ou non."""
    from ..i18n import normalize_locale
    from .registration import _pending, _purge, _send_already_registered, _user_by_email, clean_email, invite_page
    limiter.check(f"register:{client_ip(request)}", limit=5, window_s=3600)
    _valid_invite(db, token)
    if not body.accept_terms:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            "Acceptez les conditions d'utilisation et la politique de confidentialité")
    email = clean_email(body.email)
    limiter.check(f"signup:{email}", limit=3, window_s=3600)
    password_hash = hash_password(body.password)      # toujours calculé : même durée de réponse dans les deux cas
    _purge(db)
    if (known := _user_by_email(db, email)) is not None:
        await _send_already_registered(email, known.locale)
        db.commit()
    else:
        await _pending(db, email=email, name=body.name.strip(), password_hash=password_hash,
                       locale=normalize_locale(body.locale), terms=True, go=invite_page(token))
    return {"sent": True}
