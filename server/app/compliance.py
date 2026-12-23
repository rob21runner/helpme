"""Conformité : durée de conservation des données (purge automatique), export et effacement d'un compte (RGPD).

Les durées se règlent dans la configuration (HELPME_RETENTION_*). La purge tourne au démarrage puis toutes les
six heures : chaque donnée personnelle a une fin de vie, même si personne ne la supprime à la main.
"""
import asyncio
import io
import json
import logging
import zipfile
from datetime import timedelta
from pathlib import Path

from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from . import push, relay_usage
from .config import get_settings
from .db import session_scope
from .models import (AIUsage, Alert, AuthSession, ControlSession, Device, DeviceInvite, DeviceMember, Diagnosis,
                     EnrollmentCode, Message, NotificationChannel, OAuthState, PasswordReset, PendingSignup, PushSubscription,
                     RelayUsage, RepairAction, Snapshot, User, aware, now)

log = logging.getLogger("helpme.compliance")

# Version des conditions et de la politique de confidentialité. À changer quand leur contenu change : chaque aidant
# doit alors les accepter de nouveau à sa prochaine visite.
LEGAL_VERSION = "2026-12-23.3"
AI_USAGE_DAYS = 400       # coûts de l'IA (sans contenu personnel) : un exercice comptable et un mois de marge


def _unlink(base: Path, rel: str | None) -> None:
    if not rel:
        return
    path = (base / rel).resolve()
    if base.resolve() in path.parents:
        path.unlink(missing_ok=True)


def delete_snapshots(db: Session, snaps: list[Snapshot]) -> int:
    base = get_settings().snapshots_dir
    for s in snaps:
        _unlink(base, s.screenshot_file)
        db.delete(s)            # diagnostic supprimé avec (clé étrangère en cascade)
    return len(snaps)


def delete_messages(db: Session, msgs: list[Message]) -> int:
    base = get_settings().messages_dir
    for m in msgs:
        _unlink(base, m.file)
        db.delete(m)
    return len(msgs)


def remove_device_data(db: Session, device: Device) -> None:
    """Efface tout ce qu'un ordinateur a envoyé ou reçu (captures, messages, alertes, journaux), fichiers compris."""
    delete_snapshots(db, list(db.scalars(select(Snapshot).where(Snapshot.device_id == device.id))))
    delete_messages(db, list(db.scalars(select(Message).where(Message.device_id == device.id))))
    for model in (Alert, RepairAction, ControlSession):
        db.execute(delete(model).where(model.device_id == device.id))
    db.commit()
    for folder in (get_settings().snapshots_dir / device.id, get_settings().messages_dir / device.id):
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()


def purge(db: Session) -> dict:
    """Supprime ce qui a dépassé sa durée de conservation. Renvoie le nombre d'éléments supprimés par type."""
    s = get_settings()
    t = now()
    done: dict[str, int] = {}

    def older(days: int):
        return t - timedelta(days=days) if days > 0 else None

    if (cut := older(s.retention_snapshots_days)) is not None:
        done["snapshots"] = delete_snapshots(db, list(db.scalars(select(Snapshot).where(Snapshot.created_at < cut))))
    if (cut := older(s.retention_messages_days)) is not None:
        done["messages"] = delete_messages(db, list(db.scalars(select(Message).where(Message.created_at < cut))))
    if (cut := older(s.retention_alerts_days)) is not None:
        done["alerts"] = db.execute(delete(Alert).where(Alert.created_at < cut)).rowcount
    if (cut := older(s.retention_logs_days)) is not None:
        done["control_sessions"] = db.execute(delete(ControlSession).where(ControlSession.requested_at < cut)).rowcount
        done["repairs"] = db.execute(delete(RepairAction).where(RepairAction.created_at < cut)).rowcount
    done["relay_usage"] = db.execute(delete(RelayUsage).where(RelayUsage.month < relay_usage.oldest_month())).rowcount
    done["ai_usage"] = db.execute(delete(AIUsage).where(AIUsage.created_at < t - timedelta(days=AI_USAGE_DAYS))).rowcount
    # jetons expirés : sessions, codes d'appairage, invitations
    # inscriptions jamais confirmées (nom, e-mail, mot de passe haché) et liens de mot de passe : dès l'expiration
    for name, model in (("signups", PendingSignup), ("resets", PasswordReset), ("oauth_states", OAuthState)):
        done[name] = db.execute(delete(model).where(model.expires_at < t)).rowcount
    done["sessions"] = db.execute(delete(AuthSession).where(AuthSession.expires_at < t)).rowcount
    done["notifications"] = push.purge(db)
    old = t - timedelta(days=30)
    done["enrollments"] = db.execute(delete(EnrollmentCode).where(
        or_(EnrollmentCode.expires_at < old, EnrollmentCode.used_at < old))).rowcount
    done["invites"] = db.execute(delete(DeviceInvite).where(
        or_(DeviceInvite.expires_at < old, DeviceInvite.used_at < old))).rowcount
    db.commit()
    # ordinateurs retirés : leurs données sont effacées au retrait ; la fiche disparaît ensuite
    if (cut := older(s.retention_revoked_days)) is not None:
        gone = [d for d in db.scalars(select(Device).where(Device.revoked_at.is_not(None)))
                if aware(d.revoked_at) < cut]
        for d in gone:
            remove_device_data(db, d)
            db.delete(d)
        db.commit()
        done["revoked_devices"] = len(gone)
    done = {k: v for k, v in done.items() if v}
    if done:
        log.info("purge : %s", done)
    return done


async def purge_loop(every_s: int = 6 * 3600, first_after_s: int = 60) -> None:
    await asyncio.sleep(first_after_s)      # laisse le serveur démarrer avant la première purge
    while True:
        try:
            with session_scope() as db:
                await asyncio.to_thread(purge, db)
        except Exception:                 # la purge ne doit jamais arrêter le serveur
            log.exception("purge impossible")
        await asyncio.sleep(every_s)


# ------------------------------------------------------------------ droit d'accès et à la portabilité
def _iso(dt):
    return aware(dt).isoformat() if dt else None


def _row(obj, *fields) -> dict:
    out = {}
    for f in fields:
        v = getattr(obj, f)
        out[f] = _iso(v) if hasattr(v, "isoformat") else v
    return out


def export_zip(db: Session, user: User) -> bytes:
    """Toutes les données liées au compte, lisibles par une machine (JSON) avec les fichiers d'origine."""
    s = get_settings()
    buf = io.BytesIO()
    data: dict = {
        "format": "help-me-export/1",
        "generated_at": _iso(now()),
        "account": _row(user, "id", "email", "name", "locale", "created_at", "terms_version", "terms_accepted_at"),
        "sessions": [_row(a, "created_at", "expires_at", "user_agent")
                     for a in db.scalars(select(AuthSession).where(AuthSession.user_id == user.id))],
        "notifications_on": [_row(p, "created_at", "seen_at", "locale", "user_agent") for p in db.scalars(
            select(PushSubscription).where(PushSubscription.user_id == user.id))],
        "notification_channels": [_row(c, "kind", "label", "events", "only_away", "created_at") for c in db.scalars(
            select(NotificationChannel).where(NotificationChannel.user_id == user.id))],
        "connection_relay_by_month": [_row(r, "month", "sessions", "seconds", "bytes") for r in db.scalars(
            select(RelayUsage).where(RelayUsage.user_id == user.id).order_by(RelayUsage.month))],
        "shared_with_me": [_row(m, "device_id", "created_at")
                           for m in db.scalars(select(DeviceMember).where(DeviceMember.user_id == user.id))],
        "messages_written_on_shared_computers": [],
        "computers": [],
    }
    owned = list(db.scalars(select(Device).where(Device.owner_id == user.id)))
    owned_ids = {d.id for d in owned}
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for d in owned:
            snaps = list(db.scalars(select(Snapshot).where(Snapshot.device_id == d.id).order_by(Snapshot.created_at)))
            msgs = list(db.scalars(select(Message).where(Message.device_id == d.id).order_by(Message.created_at)))
            entry = _row(d, "id", "label", "hostname", "os", "agent_version", "created_at", "last_seen_at", "revoked_at")
            entry["help_requests"] = []
            for sn in snaps:
                r = _row(sn, "id", "created_at", "trigger", "active_window", "data", "screenshot_file", "seen_at")
                diag = db.get(Diagnosis, sn.id)
                if diag:
                    r["ai_diagnosis"] = _row(diag, "state", "summary", "cause", "urgency", "steps", "model", "created_at")
                entry["help_requests"].append(r)
                _add_file(z, s.snapshots_dir, sn.screenshot_file, "screenshots")
            entry["messages"] = [_row(m, "id", "created_at", "sender", "kind", "text", "file", "duration_s", "read_at")
                                 for m in msgs]
            for m in msgs:
                _add_file(z, s.messages_dir, m.file, "messages")
            entry["alerts"] = [_row(a, "created_at", "kind", "severity", "title", "detail", "tool", "evidence")
                               for a in db.scalars(select(Alert).where(Alert.device_id == d.id))]
            entry["remote_control_log"] = [_row(c, "user_id", "requested_at", "accepted_at", "ended_at", "end_reason")
                                           for c in db.scalars(select(ControlSession).where(ControlSession.device_id == d.id))]
            entry["repairs"] = [_row(r, "kind", "params", "state", "result", "created_at", "finished_at")
                                for r in db.scalars(select(RepairAction).where(RepairAction.device_id == d.id))]
            data["computers"].append(entry)
        for m in db.scalars(select(Message).where(Message.author_id == user.id)):
            if m.device_id not in owned_ids:
                data["messages_written_on_shared_computers"].append(
                    _row(m, "device_id", "created_at", "kind", "text", "duration_s"))
        z.writestr("help-me-data.json", json.dumps(data, ensure_ascii=False, indent=2, default=str))
        z.writestr("LISEZ-MOI.txt",
                   "Export de vos données Help Me (RGPD, articles 15 et 20).\n"
                   "help-me-data.json : votre compte, vos ordinateurs, demandes d'aide, messages, alertes et journaux.\n"
                   "screenshots/ et messages/ : les captures d'écran, messages vocaux et images d'origine.\n")
    return buf.getvalue()


def _add_file(z: zipfile.ZipFile, base: Path, rel: str | None, folder: str) -> None:
    if not rel:
        return
    path = (base / rel).resolve()
    if base.resolve() in path.parents and path.is_file():
        z.write(path, f"{folder}/{rel}")


# ------------------------------------------------------------------ droit à l'effacement
def erase_account(db: Session, user: User) -> list[str]:
    """Supprime le compte et tout ce qui en dépend. Renvoie les ordinateurs retirés (pour couper leurs agents).

    Les messages écrits sur l'ordinateur d'un autre aidant restent dans sa conversation, sans auteur."""
    owned = list(db.scalars(select(Device).where(Device.owner_id == user.id)))
    for d in owned:
        remove_device_data(db, d)
        db.delete(d)
    db.commit()
    db.execute(delete(PendingSignup).where(PendingSignup.email == user.email.lower()))
    db.delete(user)           # sessions, partages, invitations : cascade
    db.commit()
    return [d.id for d in owned]
