"""Partage d'un ordinateur entre plusieurs aidants : qui y a accès, et relais temps réel vers chacun."""
from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Device, DeviceMember, Snapshot, User
from .realtime import hub


def helper_ids(db: Session, device: Device) -> list[str]:
    """Propriétaire d'abord, puis les aidants invités."""
    members = db.scalars(select(DeviceMember.user_id).where(DeviceMember.device_id == device.id)).all()
    return [device.owner_id, *[m for m in members if m != device.owner_id]]


def owned_devices(db: Session, user_id: str) -> list[Device]:
    return list(db.scalars(select(Device).where(Device.owner_id == user_id, Device.revoked_at.is_(None))
                           .order_by(Device.created_at, Device.id)))


def is_member(db: Session, user: User, device: Device) -> bool:
    return device.owner_id == user.id or db.get(DeviceMember, (device.id, user.id)) is not None


async def to_helpers(db: Session, device: Device, msg: dict) -> None:
    for uid in helper_ids(db, device):
        await hub.to_user(uid, msg)


def accessible_device(db: Session, user: User, device_id: str, *, owner_only: bool = False) -> Device:
    d = db.get(Device, device_id)
    if d is None or d.revoked_at is not None or not is_member(db, user, d):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Appareil introuvable")
    if owner_only and d.owner_id != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Réservé au propriétaire de l'ordinateur")
    return d


def accessible_snapshot(db: Session, user: User, snapshot_id: str) -> Snapshot:
    s = db.get(Snapshot, snapshot_id)
    if s is None or s.device.revoked_at is not None or not is_member(db, user, s.device):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Capture introuvable")
    return s
