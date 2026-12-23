"""Gestion du service (Administration) : vue d'ensemble, comptes aidants, relais de connexion.

Réservé aux e-mails listés dans HELPME_ADMIN_EMAILS, comme le reste de l'Administration. Les droits
d'administration ne se donnent pas ici : ils restent dans l'environnement du serveur.
"""
import logging
import re
import statistics
from collections import Counter
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .. import ai_usage, relay, relay_usage
from ..app_settings import ai_limits, relay_limits
from ..config import get_settings
from ..control import control
from ..db import get_db
from ..models import (Alert, ControlSession, Device, DeviceInvite, DeviceMember, Diagnosis, Message, PendingSignup,
                      RepairAction, Snapshot, User, aware, now)
from ..realtime import hub
from ..sharing import owned_devices
from .admin import require_admin

log = logging.getLogger("helpme.admin")
router = APIRouter(prefix="/api/admin", tags=["admin"])

PERIODS = (7, 30, 90)
PAGE = 50


def iso(dt):
    return aware(dt).isoformat() if dt else None


def short_name(name: str) -> str:
    """« Claire Martin » → « Claire M. » : la vue d'ensemble n'affiche pas les noms complets."""
    parts = (name or "").split()
    if len(parts) < 2:
        return parts[0] if parts else "—"
    return f"{parts[0]} {parts[-1][0]}."


def _version_key(v: str) -> tuple:
    return tuple(int(x) if x.isdigit() else 0 for x in re.split(r"[.\-+]", v or "0"))


# ------------------------------------------------------------------ relais de connexion
def _relay_overview(db: Session) -> dict | None:
    """Le mois en cours : total et aidants qui s'en servent le plus. Rien à montrer sans relais ni usage.

    `accepted` : toutes les prises en main du mois. Sans ce repère, « 0 » ressemble à une panne alors que tout est passé
    en direct. Un ordinateur retiré emporte son journal, pas l'usage du relais : jamais moins que les relayées."""
    total = relay_usage.total(db)
    if not relay.ready() and not total["users"]:
        return None
    start = now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    accepted = db.scalar(select(func.count()).select_from(ControlSession).where(ControlSession.accepted_at >= start))
    return {"kind": relay.kind(), "limits": relay_limits(db), "total": total, "accepted": max(accepted, total["sessions"]),
            "top": [{"id": u.id, "name": short_name(u.name), "seconds": r.seconds, "bytes": r.bytes, "sessions": r.sessions,
                     "state": relay_usage.state(db, u)} for u, r in relay_usage.top(db)]}


def _relay_detail(db: Session, u: User) -> dict | None:
    r = relay_usage.of(db, u.id)
    if not relay.ready() and not r.sessions and not u.relay_access:
        return None
    return {"access": u.relay_access or "auto", "state": relay_usage.state(db, u), "seconds": r.seconds, "bytes": r.bytes,
            "sessions": r.sessions, "monthly_hours": relay_limits(db)["monthly_hours"]}


# ------------------------------------------------------------------ vue d'ensemble
@router.get("/overview")
async def overview(days: int = 30, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    if days not in PERIODS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Période inconnue")
    s = get_settings()
    t0 = now()
    since = t0 - timedelta(days=days)

    def count(model, *where) -> int:
        return db.scalar(select(func.count()).select_from(model).where(*where)) or 0

    devices = list(db.scalars(select(Device).where(Device.revoked_at.is_(None))))
    sessions = db.execute(select(ControlSession.accepted_at, ControlSession.ended_at)
                          .where(ControlSession.requested_at >= since, ControlSession.accepted_at.is_not(None))).all()
    durations = [(aware(e) - aware(a)).total_seconds() / 60 for a, e in sessions if e and a and e > a]
    repairs = Counter(db.scalars(select(RepairAction.state).where(RepairAction.created_at >= since)))
    diagnoses = Counter(db.scalars(select(Diagnosis.state).where(Diagnosis.created_at >= since)))
    alerts: dict[str, dict] = {}
    for kind, suppressed in db.execute(select(Alert.kind, Alert.suppressed).where(Alert.created_at >= since)):
        a = alerts.setdefault(kind, {"total": 0, "allowed": 0})
        a["total"] += 1
        a["allowed"] += int(bool(suppressed))
    versions = Counter(d.agent_version for d in devices if d.agent_version)
    latest = max(versions, key=_version_key) if versions else ""
    finished = repairs["done"] + repairs["failed"]
    diag_done = diagnoses["done"] + diagnoses["failed"]

    out = {
        "days": days,
        "devices": {"total": len(devices), "online": sum(1 for d in devices if hub.is_online(d.id))},
        "users": count(User),
        "ai": {"cost_usd": round(ai_usage.spent_since(db, since), 4),
               "daily_budget_usd": ai_limits(db)["daily_budget_usd"]},
        "activity": {
            "help_requests": count(Snapshot, Snapshot.created_at >= since, Snapshot.trigger == "button"),
            "control_sessions": len(sessions),
            "control_median_min": round(statistics.median(durations)) if durations else None,
            "messages": count(Message, Message.created_at >= since),
            "repairs": sum(repairs.values()),
            "repairs_ok_pct": round(100 * repairs["done"] / finished) if finished else None,
            "diagnoses": sum(diagnoses.values()),
            "diagnoses_failed": diagnoses["failed"],
            "invites_used": count(DeviceInvite, DeviceInvite.used_at >= since),
        },
        "relay": _relay_overview(db),
        "shield": alerts,
        "health": {
            "diagnoses_ok_pct": round(100 * diagnoses["done"] / diag_done, 1) if diag_done else None,
            "agent_latest": latest,
            "agent_latest_pct": round(100 * versions[latest] / sum(versions.values())) if versions else None,
            "agent_outdated": sum(n for v, n in versions.items() if v != latest),
            "pending_signups": count(PendingSignup, PendingSignup.expires_at > t0),
            "legal_missing": len(s.legal_missing),
        },
    }
    return out


# ------------------------------------------------------------------ comptes aidants
def customer_row(db: Session, u: User) -> dict:
    out = {"id": u.id, "name": u.name, "email": u.email, "devices": len(owned_devices(db, u.id)),
           "state": "admin" if get_settings().is_admin(u.email) else "none"}
    return out


@router.get("/customers")
def customers(q: str = "",
              offset: int = 0, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    where = []
    q = q.strip()[:100]
    if q:
        where.append(or_(User.email.contains(q.lower(), autoescape=True), User.name.contains(q, autoescape=True)))
    total = db.scalar(select(func.count()).select_from(User).where(*where)) or 0
    users = db.scalars(select(User).where(*where).order_by(User.created_at.desc(), User.id)
                       .offset(max(0, offset)).limit(PAGE))
    return {"total": total, "offset": max(0, offset), "page": PAGE,
            "items": [customer_row(db, u) for u in users]}


def _customer(db: Session, user_id: str) -> User:
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Compte introuvable")
    return u


def customer_detail(db: Session, u: User) -> dict:
    owned = owned_devices(db, u.id)
    ids = [d.id for d in owned]
    since = now() - timedelta(days=30)
    helpers = db.scalar(select(func.count(func.distinct(DeviceMember.user_id)))
                        .where(DeviceMember.device_id.in_(ids))) or 0 if ids else 0
    help_30d = db.scalar(select(func.count()).select_from(Snapshot)
                         .where(Snapshot.device_id.in_(ids), Snapshot.created_at >= since,
                                Snapshot.trigger == "button")) or 0 if ids else 0
    out = {
        **customer_row(db, u),
        "created_at": iso(u.created_at),
        "helpers": helpers,
        "help_requests_30d": help_30d,
        "relay": _relay_detail(db, u),
    }
    return out


@router.get("/customers/{user_id}")
def get_customer(user_id: str, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    return customer_detail(db, _customer(db, user_id))


class RelayAccessIn(BaseModel):
    access: str


@router.put("/customers/{user_id}/relay")
async def put_relay_access(user_id: str, body: RelayAccessIn, admin: User = Depends(require_admin),
                           db: Session = Depends(get_db)):
    """Relais d'un aidant : limites habituelles, sans plafond mensuel, ou suspendu (tout de suite, aide en cours comprise)."""
    if body.access not in relay_usage.ACCESS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Choix inconnu")
    u = _customer(db, user_id)
    u.relay_access = None if body.access == "auto" else body.access
    db.commit()
    log.info("Relais de %s réglé par %s : %s", u.id, admin.email, body.access)
    if body.access == "blocked":
        await control.relay_blocked(u.id)
        db.refresh(u)
    return customer_detail(db, u)
