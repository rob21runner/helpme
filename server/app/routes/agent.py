"""API utilisée par l'agent installé chez les grands-parents."""
import json
import logging

from fastapi import (APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Request, Response, UploadFile,
                     WebSocket, WebSocketDisconnect, status)
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .. import channels, emails
from ..config import get_settings
from ..db import get_db, session_scope
from ..models import Device, EnrollmentCode, Snapshot, User, aware, now
from ..notify import discord_alert
from ..control import control
from ..realtime import finish, hub
from ..sharing import to_helpers
from ..security import (client_ip, current_device, limiter, new_device_token, normalize_code, sha256,
                        websocket_device)
from ..transfer import move_device
from .devices import device_out, snapshot_summary

router = APIRouter(prefix="/api/agent", tags=["agent"])
ws_router = APIRouter(tags=["agent"])
log = logging.getLogger("helpme.agent")

MAX_META_BYTES = 256_000
IMAGE_MAGIC = {b"\xff\xd8\xff": ".jpg", b"\x89PNG\r\n\x1a\n": ".png"}


class EnrollIn(BaseModel):
    code: str = Field(max_length=20)
    hostname: str = Field(default="", max_length=255)
    os: str = Field(default="", max_length=255)
    agent_version: str = Field(default="", max_length=32)
    informed: bool = False     # la personne aidée a vu l'écran « Ce que fait Help Me » et cliqué « J'ai compris »


def agent_config(d: Device) -> dict:
    # server_url : l'agent suit un changement d'adresse du site (après avoir vérifié qu'il y est bien connu)
    return {"device_id": d.id, "label": d.label, "helper_name": d.owner.name, "server_url": get_settings().public_url}


def _code(db: Session, code: str) -> EnrollmentCode | None:
    return db.scalar(select(EnrollmentCode).where(EnrollmentCode.code_hash == sha256(normalize_code(code))))


async def _use_code(db: Session, code: str) -> EnrollmentCode:
    """Réserve un code d'appairage : il ne sert qu'une fois."""
    e = _code(db, code)
    if e is None or e.used_at is not None or aware(e.expires_at) < now():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Code invalide ou expiré")
    # Usage unique, même avec deux envois simultanés du même code : le code est réservé par une mise à jour
    # conditionnelle, qu'une seule requête voit réussir.
    claimed = db.execute(update(EnrollmentCode).where(EnrollmentCode.code_hash == e.code_hash,
                                                      EnrollmentCode.used_at.is_(None)).values(used_at=now()))
    db.commit()
    if claimed.rowcount != 1:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Code invalide ou expiré")
    return e


@router.post("/enroll")
async def enroll(body: EnrollIn, request: Request, db: Session = Depends(get_db)):
    limiter.check(f"enroll:{client_ip(request)}", limit=10, window_s=600)
    e = await _use_code(db, body.code)
    token = new_device_token()
    d = Device(owner_id=e.owner_id, label=e.label, hostname=body.hostname, os=body.os,
               agent_version=body.agent_version, token_hash=sha256(token), last_seen_at=now(),
               informed_at=now() if body.informed else None)
    db.add(d)
    db.flush()
    e.used_at, e.device_id = now(), d.id
    db.commit()
    log.info("Appareil appairé : %s (%s)", d.label, d.hostname)
    return {**agent_config(d), "token": token}


class TransferIn(BaseModel):
    code: str = Field(max_length=20)


@router.post("/transfer/preview")
def preview_transfer(body: TransferIn, request: Request, device: Device = Depends(current_device),
                     db: Session = Depends(get_db)):
    """À qui appartient ce code ? Affiché sur l'ordinateur aidé avant de confirmer ; le code n'est pas utilisé."""
    limiter.check(f"enroll:{client_ip(request)}", limit=10, window_s=600)
    e = _code(db, body.code)
    if e is None or e.used_at is not None or aware(e.expires_at) < now():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Code invalide ou expiré")
    new = db.get(User, e.owner_id)
    same = new.id == device.owner_id
    return {"current": device.owner.name, "new": new.name, "same": same}


@router.post("/transfer")
async def transfer(body: TransferIn, request: Request, tasks: BackgroundTasks, device: Device = Depends(current_device),
                   db: Session = Depends(get_db)):
    """Change d'aidant, depuis l'ordinateur aidé (voir transfer.py). L'identifiant et le jeton restent les mêmes :
    une réponse perdue en route ne déconnecte pas l'ordinateur."""
    limiter.check(f"enroll:{client_ip(request)}", limit=10, window_s=600)
    e = _code(db, body.code)
    if e is not None and e.owner_id == device.owner_id and (e.used_at is None or e.device_id == device.id):
        return agent_config(device)            # déjà chez cet aidant (même demande envoyée deux fois, par exemple)
    e = await _use_code(db, body.code)
    mail = await move_device(db, device, e)
    tasks.add_task(emails.send, "device_transferred", **mail)
    return agent_config(device)


@router.get("/me")
def agent_me(device: Device = Depends(current_device)):
    return agent_config(device)


async def _read_limited(upload: UploadFile, limit: int) -> bytes:
    buf = bytearray()
    while chunk := await upload.read(64 * 1024):
        buf += chunk
        if len(buf) > limit:
            raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "Capture trop volumineuse")
    return bytes(buf)


def _image_ext(data: bytes) -> str:
    for magic, ext in IMAGE_MAGIC.items():
        if data.startswith(magic):
            return ext
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Format d'image non supporté")


@router.post("/snapshots", status_code=201)
async def upload_snapshot(
    meta: str = Form(...),
    screenshot: UploadFile | None = File(None),
    device: Device = Depends(current_device),
    db: Session = Depends(get_db),
):
    s = get_settings()
    limiter.check(f"snap:{device.id}", limit=1, window_s=s.snapshot_min_interval_s)
    if len(meta.encode()) > MAX_META_BYTES:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "Métadonnées trop volumineuses")
    try:
        # NaN et Infinity ne sont pas du JSON : relus tels quels, ils rendraient la fiche impossible à afficher
        data = json.loads(meta, parse_constant=lambda _: None)
        assert isinstance(data, dict)
    except (ValueError, AssertionError, RecursionError):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Métadonnées invalides")

    snap = Snapshot(device_id=device.id, trigger=str(data.get("trigger", "button"))[:20],
                    active_window=str(data.get("active_window", ""))[:1000], data=data)
    db.add(snap)
    db.flush()

    if screenshot is not None:
        img = await _read_limited(screenshot, s.snapshot_max_bytes)
        if img:
            rel = f"{device.id}/{snap.id}{_image_ext(img)}"
            path = s.snapshots_dir / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(img)
            snap.screenshot_file = rel

    device.last_seen_at = now()
    sysinfo = data.get("system") or {}
    if isinstance(sysinfo, dict):
        device.hostname = str(sysinfo.get("hostname", device.hostname))[:255]
        device.os = str(sysinfo.get("os", device.os))[:255]
    if data.get("agent_version"):
        device.agent_version = str(data["agent_version"])[:32]
    db.commit()

    summary = snapshot_summary(snap)
    await to_helpers(db, device, {"type": "snapshot.new", "device": device_out(device, db), "snapshot": summary})
    channels.notify(db, device, "help", f"/app#/snapshot/{snap.id}", f"help-{device.id}")
    await discord_alert(device.label, snap.active_window, f"{s.public_url}/#/snapshot/{snap.id}")
    # pas d'analyse automatique : l'aidant la lance s'il le souhaite (quota d'analyses limité)
    return summary


# ------------------------------------------------------------------ mises à jour automatiques
def version_tuple(v: str) -> tuple[int, ...]:
    """« 1.2.10 » → (1, 2, 10) ; tout ce qui n'est pas un numéro simple vaut (0,)."""
    try:
        return tuple(int(x) for x in v.strip().split("-")[0].split("."))
    except ValueError:
        return (0,)


def latest_release() -> dict | None:
    """Dernière version publiée par scripts/build-agent.ps1 (fichier signé + signature)."""
    rel = get_settings().releases_dir
    try:
        info = json.loads((rel / "latest.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not info.get("signature") or not info.get("version") or not (rel / "helpme-setup.exe").is_file():
        return None
    return info


@router.get("/update")
def check_update(version: str = "", device: Device = Depends(current_device), db: Session = Depends(get_db)):
    """L'agent demande s'il existe une version plus récente. 204 = rien à faire.

    La signature (minisign, clé privée hors serveur) est vérifiée par l'agent : un serveur compromis ne peut
    pas faire installer un programme qu'il aurait fabriqué, ni revenir à une ancienne version.
    """
    if version and version[:32] != device.agent_version:
        device.agent_version = version[:32]
        db.commit()
    info = latest_release()
    if info is None or version_tuple(info["version"]) <= version_tuple(version):
        return Response(status_code=204)
    size = (get_settings().releases_dir / "helpme-setup.exe").stat().st_size
    return {"version": info["version"], "signature": info["signature"], "size": size}


@router.get("/update/download")
def download_update(device: Device = Depends(current_device)):
    if latest_release() is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Aucune mise à jour.")
    return FileResponse(get_settings().releases_dir / "helpme-setup.exe", media_type="application/octet-stream",
                        headers={"Cache-Control": "no-store"})


@router.get("/update/service")
def check_service_update(request: Request, version: str = ""):
    """Mise à jour du module administrateur (service Windows, sans identifiant d'appareil).

    Public : le programme n'est pas secret et sa signature est vérifiée par le service.
    """
    limiter.check(f"svc-update:{client_ip(request)}", limit=30, window_s=3600)
    info = latest_release()
    exe = get_settings().releases_dir / "helpme-agent.exe"
    if (info is None or not info.get("agent_signature") or not exe.is_file()
            or version_tuple(info["version"]) <= version_tuple(version)):
        return Response(status_code=204)
    return {"version": info["version"], "signature": info["agent_signature"], "size": exe.stat().st_size}


@router.get("/update/service/download")
def download_service_update(request: Request):
    limiter.check(f"svc-download:{client_ip(request)}", limit=10, window_s=3600)
    exe = get_settings().releases_dir / "helpme-agent.exe"
    if not exe.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Aucune mise à jour.")
    return FileResponse(exe, media_type="application/octet-stream", headers={"Cache-Control": "no-store"})


# ------------------------------------------------------------------ module administrateur
@router.get("/control/{session_id}")
def control_active(session_id: str, device: Device = Depends(current_device)):
    """Le service Windows ne donne accès aux fenêtres administrateur que si une prise de contrôle,
    acceptée par la personne aidée, est réellement en cours sur cet appareil."""
    s = control.sessions.get(session_id[:64])
    if s is None or s.device_id != device.id or s.state != "active":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Aucune prise de contrôle en cours.")
    return {"active": True}


# ------------------------------------------------------------------ présence temps réel
@ws_router.websocket("/ws/agent")
async def agent_ws(ws: WebSocket, db: Session = Depends(get_db)):
    device = websocket_device(ws, db)
    if device is None:
        await ws.close(code=4401)
        return
    device_id = device.id
    await ws.accept()
    try:
        # tout ce qui suit l'inscription est protégé : sinon l'ordinateur resterait « en ligne » pour toujours
        await hub.add_agent(device_id, ws)
        try:
            device.last_seen_at = now()
            db.commit()
            await to_helpers(db, device, {"type": "device.update", "device": device_out(device, db)})
        finally:
            db.close()
        while True:
            msg = await ws.receive_json()
            if not isinstance(msg, dict):
                continue
            if msg.get("type") == "ping":
                await ws.send_json({"type": "pong"})
            elif str(msg.get("type", "")).startswith("control."):
                await control.from_agent(device_id, msg)
    except (WebSocketDisconnect, ValueError):
        pass
    finally:
        await finish(_agent_left(device_id, ws))


async def _agent_left(device_id: str, ws: WebSocket) -> None:
    if not await hub.remove_agent(device_id, ws):
        return                                    # déjà remplacé par une connexion plus récente
    await control.agent_closed(device_id)
    with session_scope() as db:
        d = db.get(Device, device_id)
        if d is not None:
            d.last_seen_at = now()
            db.commit()
            await to_helpers(db, d, {"type": "device.update", "device": device_out(d, db)})
