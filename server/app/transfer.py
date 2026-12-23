"""Changement d'aidant : un ordinateur déjà installé passe sur le compte de quelqu'un d'autre.

Cela se décide sur l'ordinateur aidé : le nouvel aidant crée un code (« Ajouter un ordinateur »), on le tape dans
« Changer d'aidant ». L'ancien aidant n'a rien à faire, il est prévenu par e-mail. Le nouveau repart de zéro : les
captures, messages et journaux échangés avec l'ancien sont effacés, jamais transmis.
"""
import logging

from sqlalchemy import delete
from sqlalchemy.orm import Session

from . import emails
from .compliance import remove_device_data
from .control import control
from .models import Device, DeviceInvite, DeviceMember, EnrollmentCode, User, now
from .realtime import hub
from .sharing import helper_ids

log = logging.getLogger("helpme.transfer")


async def move_device(db: Session, d: Device, e: EnrollmentCode) -> dict:
    """Rattache l'ordinateur au compte du code (déjà réservé). Renvoie de quoi prévenir l'ancien aidant."""
    old, label, before = d.owner, d.label, helper_ids(db, d)
    new = db.get(User, e.owner_id)
    db.execute(delete(DeviceMember).where(DeviceMember.device_id == d.id))
    db.execute(delete(DeviceInvite).where(DeviceInvite.device_id == d.id))
    d.owner, d.label = new, e.label
    d.created_at = d.informed_at = now()      # le plus récent du compte : ne prend la place d'aucun autre ordinateur
    e.used_at, e.device_id = now(), d.id
    remove_device_data(db, d)                 # même transaction : le nouvel aidant ne voit jamais l'historique
    db.refresh(d)
    # prise de contrôle et connexion en cours fermées : l'ordinateur se reconnecte seul, chez le nouvel aidant
    await hub.kick_agent(d.id)
    await control.agent_closed(d.id)
    for uid in before:
        if uid != new.id:
            await hub.to_user(uid, {"type": "device.removed", "device_id": d.id})
    log.info("Ordinateur %s : changement d'aidant (%s -> %s)", d.id, old.id, new.id)
    return {"to": old.email, "locale": old.locale, "name": old.name, "device": label,
            "helper": emails.safe_name(new.name) or "?", "link": emails.url("/app")}
