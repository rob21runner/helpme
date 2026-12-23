"""Messagerie permanente aidant ↔ aidé : texte, messages vocaux, photos d'écran.

Toujours disponible (pas seulement pendant une prise de contrôle). Les messages sont gardés (historique) ;
les fichiers sont servis uniquement à l'aidant propriétaire de l'appareil et à cet appareil.
"""
from datetime import datetime

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .. import channels
from ..config import get_settings
from ..db import get_db
from ..models import Device, Message, User, now
from ..notify import discord_message_alert
from ..realtime import hub
from ..sharing import to_helpers
from ..security import current_device, current_user, limiter
from .devices import device_out, iso, own_device

router = APIRouter(prefix="/api", tags=["messages"])

MAX_TEXT = 2000
MAX_AUDIO = 3_000_000           # ~3 min de voix en Opus
MAX_IMAGE = 6_000_000
AUDIO_MAGIC = {b"\x1a\x45\xdf\xa3": ("audio/webm", ".webm"), b"OggS": ("audio/ogg", ".ogg")}
IMAGE_MAGIC = {b"\xff\xd8\xff": ("image/jpeg", ".jpg"), b"\x89PNG\r\n\x1a\n": ("image/png", ".png")}


def message_out(m: Message) -> dict:
    return {
        "id": m.id, "device_id": m.device_id, "sender": m.sender, "kind": m.kind, "text": m.text,
        "has_file": bool(m.file), "duration_s": m.duration_s, "created_at": iso(m.created_at),
        "read": m.read_at is not None, "author": m.author.name if m.author else None,
        "author_id": m.author_id,
    }


def unread_from_device(db: Session, device_id: str) -> int:
    return db.query(Message).filter(Message.device_id == device_id, Message.sender == "device",
                                    Message.read_at.is_(None)).count()


def list_for(db: Session, device_id: str, before: str | None, limit: int) -> list[dict]:
    q = select(Message).where(Message.device_id == device_id)
    if before:
        try:
            q = q.where(Message.created_at < datetime.fromisoformat(before))
        except ValueError:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Date invalide")
    rows = db.scalars(q.order_by(Message.created_at.desc()).limit(max(1, min(limit, 200)))).all()
    return [message_out(m) for m in reversed(rows)]


def sniff(data: bytes, kind: str) -> tuple[str, str]:
    table = AUDIO_MAGIC if kind == "audio" else IMAGE_MAGIC
    for magic, info in table.items():
        if data.startswith(magic):
            return info
    raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Format non pris en charge")


async def read_limited(upload: UploadFile, limit: int) -> bytes:
    data = await upload.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "Fichier trop volumineux")
    if not data:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Fichier vide")
    return data


async def create_message(db: Session, device: Device, sender: str, *, text: str = "", kind: str = "text",
                         data: bytes | None = None, duration_s: float | None = None,
                         author: User | None = None) -> Message:
    m = Message(device_id=device.id, sender=sender, kind=kind, text=text.strip()[:MAX_TEXT],
                author_id=author.id if author else None)
    db.add(m)
    db.flush()
    if data is not None:
        mime, ext = sniff(data, kind)
        rel = f"{device.id}/{m.id}{ext}"
        path = get_settings().messages_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        m.file, m.mime = rel, mime
        if duration_s is not None:
            m.duration_s = max(0.0, min(float(duration_s), 600.0))
    db.commit()

    out = message_out(m)
    # temps réel des deux côtés (chaque partie voit aussi ses propres envois sur ses autres écrans)
    await to_helpers(db, device, {"type": "message.new", "device": device_out(device, db), "message": out})
    await hub.to_agent(device.id, {"type": "chat.message", "message": out})
    if sender == "device":
        channels.notify(db, device, "message", f"/app#/messages/{device.id}", f"msg-{device.id}")
        await discord_message_alert(device.label, f"{get_settings().public_url}/#/messages/{device.id}")
    return m


def serve_file(m: Message) -> FileResponse:
    base = get_settings().messages_dir.resolve()
    path = (base / (m.file or "")).resolve()
    if not m.file or base not in path.parents or not path.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Fichier introuvable")
    return FileResponse(path, media_type=m.mime or "application/octet-stream",
                        headers={"Cache-Control": "private, max-age=86400"})


def remove_device_files(device_id: str) -> None:
    folder = get_settings().messages_dir / device_id
    if folder.is_dir():
        for f in folder.iterdir():
            f.unlink(missing_ok=True)
        folder.rmdir()


class TextIn(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_TEXT)


# ------------------------------------------------------------------ côté aidant (dashboard)
@router.get("/devices/{device_id}/messages")
def helper_list(device_id: str, before: str | None = None, limit: int = 50,
                user: User = Depends(current_user), db: Session = Depends(get_db)):
    d = own_device(db, user, device_id)
    return list_for(db, d.id, before, limit)


@router.post("/devices/{device_id}/messages", status_code=201)
async def helper_send_text(device_id: str, body: TextIn, user: User = Depends(current_user),
                           db: Session = Depends(get_db)):
    d = own_device(db, user, device_id)
    limiter.check(f"msg:user:{user.id}", limit=60, window_s=300)
    return message_out(await create_message(db, d, "helper", text=body.text, author=user))


@router.post("/devices/{device_id}/messages/media", status_code=201)
async def helper_send_media(device_id: str, kind: str = Form(...), duration_s: float | None = Form(None),
                            text: str = Form(""), file: UploadFile = File(...),
                            user: User = Depends(current_user), db: Session = Depends(get_db)):
    d = own_device(db, user, device_id)
    if kind not in ("audio", "image"):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Type invalide")
    limiter.check(f"msg:user:{user.id}", limit=60, window_s=300)
    data = await read_limited(file, MAX_AUDIO if kind == "audio" else MAX_IMAGE)
    return message_out(await create_message(db, d, "helper", text=text, kind=kind, data=data, duration_s=duration_s,
                                                  author=user))


@router.post("/devices/{device_id}/messages/read")
async def helper_mark_read(device_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    d = own_device(db, user, device_id)
    db.execute(update(Message).where(Message.device_id == d.id, Message.sender == "device",
                                     Message.read_at.is_(None)).values(read_at=now()))
    db.commit()
    await hub.to_agent(d.id, {"type": "chat.read", "by": "helper"})
    await hub.to_user(user.id, {"type": "device.update", "device": device_out(d, db)})
    return {"ok": True}


@router.get("/messages/{message_id}/file")
def helper_file(message_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    m = db.get(Message, message_id)
    if m is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Message introuvable")
    own_device(db, user, m.device_id)
    return serve_file(m)


# ------------------------------------------------------------------ côté aidé (agent)
@router.get("/agent/messages")
def device_list(before: str | None = None, limit: int = 50, device: Device = Depends(current_device),
                db: Session = Depends(get_db)):
    return list_for(db, device.id, before, limit)


@router.post("/agent/messages", status_code=201)
async def device_send_text(body: TextIn, device: Device = Depends(current_device), db: Session = Depends(get_db)):
    limiter.check(f"msg:device:{device.id}", limit=30, window_s=300)
    return message_out(await create_message(db, device, "device", text=body.text))


@router.post("/agent/messages/media", status_code=201)
async def device_send_media(request: Request, kind: str = Form(...), duration_s: float | None = Form(None),
                            text: str = Form(""), file: UploadFile = File(...),
                            device: Device = Depends(current_device), db: Session = Depends(get_db)):
    if kind not in ("audio", "image"):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Type invalide")
    limiter.check(f"msg:device:{device.id}", limit=30, window_s=300)
    data = await read_limited(file, MAX_AUDIO if kind == "audio" else MAX_IMAGE)
    return message_out(await create_message(db, device, "device", text=text, kind=kind, data=data,
                                            duration_s=duration_s))


@router.post("/agent/messages/read")
async def device_mark_read(device: Device = Depends(current_device), db: Session = Depends(get_db)):
    db.execute(update(Message).where(Message.device_id == device.id, Message.sender == "helper",
                                     Message.read_at.is_(None)).values(read_at=now()))
    db.commit()
    await to_helpers(db, device, {"type": "message.read", "device_id": device.id})
    return {"ok": True}


@router.get("/agent/messages/{message_id}/file")
def device_file(message_id: str, device: Device = Depends(current_device), db: Session = Depends(get_db)):
    m = db.get(Message, message_id)
    if m is None or m.device_id != device.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Message introuvable")
    return serve_file(m)
