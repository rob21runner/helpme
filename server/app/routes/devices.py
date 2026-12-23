"""API du dashboard : appareils, codes d'appairage, snapshots."""
import json
import logging
from datetime import timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..control import control
from ..db import get_db
from ..models import Alert, Device, DeviceMember, EnrollmentCode, Message, Snapshot, User, aware, now
from ..realtime import finish, hub
from ..releases import installer_info
from ..sharing import accessible_device, accessible_snapshot
from ..security import SESSION_COOKIE, current_user, new_enrollment_code, sha256, websocket_user

log = logging.getLogger("helpme.devices")
router = APIRouter(prefix="/api", tags=["dashboard"])
ws_router = APIRouter(tags=["dashboard"])


def iso(dt):
    dt = aware(dt)
    return dt.isoformat() if dt else None


def snapshot_summary(s: Snapshot) -> dict:
    return {
        "id": s.id, "device_id": s.device_id, "created_at": iso(s.created_at), "trigger": s.trigger,
        "active_window": s.active_window, "seen": s.seen_at is not None,
        "has_screenshot": bool(s.screenshot_file),
    }


def device_out(d: Device, db: Session) -> dict:
    last = db.scalar(select(Snapshot).where(Snapshot.device_id == d.id).order_by(Snapshot.created_at.desc()).limit(1))
    unseen = db.query(Snapshot).filter(Snapshot.device_id == d.id, Snapshot.seen_at.is_(None)).count()
    return {
        "id": d.id, "label": d.label, "hostname": d.hostname, "os": d.os, "agent_version": d.agent_version,
        "online": hub.is_online(d.id), "last_seen_at": iso(d.last_seen_at), "created_at": iso(d.created_at),
        "last_snapshot": snapshot_summary(last) if last else None, "unseen": unseen,
        "unread_messages": db.query(Message).filter(Message.device_id == d.id, Message.sender == "device",
                                                    Message.read_at.is_(None)).count(),
        "alerts_unseen": db.query(Alert).filter(Alert.device_id == d.id, Alert.seen_at.is_(None)).count(),
        "owner_id": d.owner_id, "owner_name": d.owner.name,
        "helpers": db.query(DeviceMember).filter(DeviceMember.device_id == d.id).count() + 1,
    }


def own_device(db: Session, user: User, device_id: str, *, owner_only: bool = False) -> Device:
    """Ordinateur accessible à cet aidant (propriétaire ou aidant invité)."""
    return accessible_device(db, user, device_id, owner_only=owner_only)


def own_snapshot(db: Session, user: User, snapshot_id: str) -> Snapshot:
    return accessible_snapshot(db, user, snapshot_id)


# ------------------------------------------------------------------ appareils
@router.get("/devices")
def list_devices(user: User = Depends(current_user), db: Session = Depends(get_db)):
    shared = select(DeviceMember.device_id).where(DeviceMember.user_id == user.id)
    devices = db.scalars(select(Device).where(or_(Device.owner_id == user.id, Device.id.in_(shared)),
                                              Device.revoked_at.is_(None))
                         .order_by(Device.created_at)).all()
    return [device_out(d, db) for d in devices]


class DevicePatch(BaseModel):
    label: str = Field(min_length=1, max_length=80)


@router.patch("/devices/{device_id}")
def rename_device(device_id: str, body: DevicePatch, user: User = Depends(current_user), db: Session = Depends(get_db)):
    d = own_device(db, user, device_id, owner_only=True)
    d.label = body.label.strip()
    db.commit()
    return device_out(d, db)


@router.delete("/devices/{device_id}")
async def revoke_device(device_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    d = own_device(db, user, device_id, owner_only=True)
    d.revoked_at = now()
    db.commit()
    await hub.kick_agent(d.id)
    await control.agent_closed(d.id)
    from ..compliance import remove_device_data   # captures, messages, alertes, journaux : effacés au retrait
    remove_device_data(db, d)
    return {"ok": True}


# ------------------------------------------------------------------ appairage
class EnrollmentIn(BaseModel):
    label: str = Field(min_length=1, max_length=80)


def new_enrollment(db: Session, user: User, body: EnrollmentIn) -> tuple[str, EnrollmentCode]:
    code = new_enrollment_code()
    e = EnrollmentCode(code_hash=sha256(code), owner_id=user.id, label=body.label.strip(),
                       expires_at=now() + timedelta(hours=get_settings().enrollment_ttl_hours))
    db.add(e)
    db.commit()
    return code, e


@router.post("/enrollments")
def create_enrollment(body: EnrollmentIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    code, e = new_enrollment(db, user, body)
    return {"code": code, "label": e.label, "expires_at": iso(e.expires_at)}


# ------------------------------------------------------------------ installeur personnalisé
@router.get("/installer")
def installer_status(user: User = Depends(current_user)):
    info = installer_info()
    if info is None:
        return {"available": False}
    return {"available": True, "version": info["version"], "size": info["size"]}


@router.post("/installer")
def download_installer(body: EnrollmentIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Crée un code d'appairage et sert l'installeur avec ce code dans son nom de fichier :
    une fois installé, l'agent le lit et s'appaire tout seul (le nom survit à la signature du code)."""
    info = installer_info()
    if info is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Aucun installeur n'est disponible sur ce serveur")
    code, e = new_enrollment(db, user, body)
    filename = f"HelpMe-Installer-{code}.exe"
    return FileResponse(info["path"], media_type="application/vnd.microsoft.portable-executable", filename=filename,
                        headers={"Cache-Control": "no-store", "X-Enrollment-Code": code,
                                 "X-Enrollment-Expires": iso(e.expires_at)})


# ------------------------------------------------------------------ snapshots
@router.get("/devices/{device_id}/snapshots")
def list_snapshots(device_id: str, limit: int = 50, user: User = Depends(current_user), db: Session = Depends(get_db)):
    d = own_device(db, user, device_id)
    rows = db.scalars(select(Snapshot).where(Snapshot.device_id == d.id)
                      .order_by(Snapshot.created_at.desc()).limit(min(max(limit, 1), 200))).all()
    return [snapshot_summary(s) for s in rows]


@router.get("/snapshots/{snapshot_id}")
def get_snapshot(snapshot_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    s = own_snapshot(db, user, snapshot_id)
    if s.seen_at is None:
        s.seen_at = now()
        db.commit()
    return {**snapshot_summary(s), "data": s.data, "device_label": s.device.label}


@router.get("/snapshots/{snapshot_id}/screenshot")
def get_screenshot(snapshot_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    s = own_snapshot(db, user, snapshot_id)
    if not s.screenshot_file:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Pas de capture d'écran")
    path = (get_settings().snapshots_dir / s.screenshot_file).resolve()
    if get_settings().snapshots_dir.resolve() not in path.parents or not path.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Fichier manquant")
    media = {".jpg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}.get(Path(path).suffix, "application/octet-stream")
    return FileResponse(path, media_type=media, headers={"Cache-Control": "private, max-age=86400"})


# ------------------------------------------------------------------ temps réel
@ws_router.websocket("/ws/dashboard")
async def dashboard_ws(ws: WebSocket, db: Session = Depends(get_db)):
    user = websocket_user(ws, db)
    if user is None:
        await ws.close(code=4401)
        return
    user_id = user.id
    db.expunge(user)                   # objet détaché, utilisable après fermeture de la session BD
    db.close()                         # ne garde pas de connexion BD ouverte pendant la durée du WS
    ws.state.session_hash = sha256(ws.cookies.get(SESSION_COOKIE, ""))   # fermée à la déconnexion de cette session
    await ws.accept()
    hub.add_dashboard(user_id, ws)
    try:
        while True:
            text = await ws.receive_text()
            if text == "ping":
                continue
            try:
                msg = json.loads(text)
            except ValueError:
                continue
            if isinstance(msg, dict) and msg.get("type") == "visible":
                ws.state.visible = msg.get("value") is not False
            elif isinstance(msg, dict) and str(msg.get("type", "")).startswith("control."):
                await control.from_dashboard(user, ws, msg)
    except WebSocketDisconnect:
        pass
    finally:
        hub.remove_dashboard(user_id, ws)
        await finish(control.dashboard_closed(ws))
