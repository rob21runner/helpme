"""Protection et dépannage : alertes anti-arnaque, réparations en un clic, pré-diagnostic par IA."""
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import ai_usage, channels, diagnosis
from ..actions import CATALOG, normalize_params
from ..config import get_settings
from ..db import get_db
from ..models import Alert, Device, DevicePolicy, Diagnosis, RepairAction, User, now
from ..notify import discord_security_alert
from ..realtime import hub
from ..sharing import to_helpers
from ..security import current_device, current_user, limiter
from .devices import device_out, iso, own_device, own_snapshot

router = APIRouter(prefix="/api", tags=["care"])

ALERT_KINDS = {"remote_tool", "scam_page", "remote_banking"}


def alert_out(a: Alert) -> dict:
    return {"id": a.id, "device_id": a.device_id, "kind": a.kind, "severity": a.severity, "title": a.title,
            "detail": a.detail, "tool": a.tool, "suppressed": a.suppressed, "created_at": iso(a.created_at),
            "label": a.label, "evidence": a.evidence, "evidence_source": a.evidence_source,
            "seen": a.seen_at is not None}


def action_out(a: RepairAction) -> dict:
    return {"id": a.id, "device_id": a.device_id, "kind": a.kind, "label": CATALOG.get(a.kind, {}).get("label", a.kind),
            "params": a.params, "state": a.state, "result": a.result, "result_vars": a.result_vars, "source": a.source,
            "created_at": iso(a.created_at), "finished_at": iso(a.finished_at)}


def policy(db: Session, device_id: str) -> DevicePolicy:
    p = db.get(DevicePolicy, device_id)
    if p is None:
        p = DevicePolicy(device_id=device_id, allowed_tools=[])
        db.add(p)
    return p


# ------------------------------------------------------------------ alertes (agent → aidant)
class AlertIn(BaseModel):
    kind: str = Field(max_length=30)
    severity: str = Field(default="warning", max_length=10)
    title: str = Field(default="", max_length=200)
    detail: str = Field(default="", max_length=2000)
    tool: str = Field(default="", max_length=80)
    label: str = Field(default="", max_length=80)
    evidence: str = Field(default="", max_length=300)
    evidence_source: str = Field(default="", max_length=10)


@router.post("/agent/alerts", status_code=201)
async def raise_alert(body: AlertIn, device: Device = Depends(current_device), db: Session = Depends(get_db)):
    if body.kind not in ALERT_KINDS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Type d'alerte inconnu")
    limiter.check(f"alert:{device.id}", limit=20, window_s=3600)
    tool = body.tool.strip().lower()
    p = db.get(DevicePolicy, device.id)
    # Outil de prise en main que l'aidant utilise lui-même : on garde une trace, sans alarmer la personne.
    suppressed = body.kind == "remote_tool" and bool(tool) and p is not None and tool in p.allowed_tools
    a = Alert(device_id=device.id, kind=body.kind, severity="critical" if body.severity == "critical" else "warning",
              title=body.title.strip(), detail=body.detail.strip(), tool=tool, suppressed=suppressed,
              label=body.label.strip() or None, evidence=body.evidence.strip() or None,
              evidence_source=body.evidence_source if body.evidence_source in ("title", "screen") else None)
    if suppressed:
        a.seen_at = now()
    db.add(a)
    db.commit()
    if not suppressed:
        await to_helpers(db, device, {"type": "alert.new", "device": device_out(device, db), "alert": alert_out(a)})
        channels.notify(db, device, "alert", f"/app#/device/{device.id}", f"alert-{device.id}")
        await discord_security_alert(device.label, a.title, f"{get_settings().public_url}/#/device/{device.id}")
    return {"id": a.id, "suppress": suppressed}


@router.get("/devices/{device_id}/alerts")
def list_alerts(device_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    d = own_device(db, user, device_id)
    rows = db.scalars(select(Alert).where(Alert.device_id == d.id).order_by(Alert.created_at.desc()).limit(30)).all()
    return {"alerts": [alert_out(a) for a in rows], "allowed_tools": policy(db, d.id).allowed_tools}


class SeenIn(BaseModel):
    allow_tool: bool = False


@router.post("/alerts/{alert_id}/seen")
async def alert_seen(alert_id: str, body: SeenIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    a = db.get(Alert, alert_id)
    if a is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Alerte introuvable")
    d = own_device(db, user, a.device_id)
    if body.allow_tool:      # ne plus alerter pour un logiciel de prise en main : décision du propriétaire seul
        own_device(db, user, a.device_id, owner_only=True)
    a.seen_at = a.seen_at or now()
    if body.allow_tool and a.kind == "remote_tool" and a.tool:
        p = policy(db, d.id)
        if a.tool not in p.allowed_tools:
            p.allowed_tools = [*p.allowed_tools, a.tool][:20]
    db.commit()
    await hub.to_user(user.id, {"type": "device.update", "device": device_out(d, db)})
    return alert_out(a)


class AllowedIn(BaseModel):
    allowed_tools: list[str] = Field(default_factory=list, max_length=20)


@router.put("/devices/{device_id}/allowed-tools")
def set_allowed_tools(device_id: str, body: AllowedIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    d = own_device(db, user, device_id, owner_only=True)   # un aidant invité ne fait pas taire le bouclier
    policy(db, d.id).allowed_tools = sorted({t.strip().lower()[:80] for t in body.allowed_tools if t.strip()})
    db.commit()
    return {"allowed_tools": policy(db, d.id).allowed_tools}


# ------------------------------------------------------------------ réparations en un clic
class ActionIn(BaseModel):
    kind: str = Field(max_length=30)
    params: dict = Field(default_factory=dict)
    source: str = Field(default="manual", max_length=10)


@router.get("/actions/catalog")
def catalog(user: User = Depends(current_user)):
    return [{"kind": k, "label": v["label"], "when": v["when"]} for k, v in CATALOG.items()]


@router.post("/devices/{device_id}/actions", status_code=201)
async def run_action(device_id: str, body: ActionIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    d = own_device(db, user, device_id)
    params = normalize_params(body.kind, body.params)
    if params is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Réparation inconnue ou paramètres invalides")
    if not hub.is_online(d.id):
        raise HTTPException(status.HTTP_409_CONFLICT, "L'ordinateur n'est pas connecté")
    limiter.check(f"action:{user.id}", limit=20, window_s=600)
    a = RepairAction(device_id=d.id, kind=body.kind, params=params, created_by=user.id,
                     source="diagnosis" if body.source == "diagnosis" else "manual")
    db.add(a)
    db.commit()
    notice = CATALOG[a.kind]["notice"].format(**params)
    await hub.to_agent(d.id, {"type": "action.run", "action": {"id": a.id, "kind": a.kind, "params": params,
                                                                "notice": notice,
                                                                "notice_template": CATALOG[a.kind]["notice"]}})
    return action_out(a)


@router.get("/devices/{device_id}/actions")
def list_actions(device_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    d = own_device(db, user, device_id)
    rows = db.scalars(select(RepairAction).where(RepairAction.device_id == d.id)
                      .order_by(RepairAction.created_at.desc()).limit(20)).all()
    return [action_out(a) for a in rows]


class ResultIn(BaseModel):
    ok: bool
    message: str = Field(default="", max_length=500)
    template: str = Field(default="", max_length=200)      # phrase-modèle française, traduite par le dashboard
    vars: dict[str, str | int] = Field(default_factory=dict, max_length=5)


@router.get("/agent/actions/{action_id}")
def agent_action(action_id: str, device: Device = Depends(current_device), db: Session = Depends(get_db)):
    """Vérifiée par le service administrateur avant une réparation qui demande des droits élevés."""
    a = db.get(RepairAction, action_id)
    if a is None or a.device_id != device.id or a.state != "running":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Aucune réparation en cours")
    return {"id": a.id, "kind": a.kind, "params": a.params}


@router.post("/agent/actions/{action_id}/result")
async def action_result(action_id: str, body: ResultIn, device: Device = Depends(current_device),
                        db: Session = Depends(get_db)):
    a = db.get(RepairAction, action_id)
    if a is None or a.device_id != device.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Réparation introuvable")
    if a.state == "running":
        a.state = "done" if body.ok else "failed"
        clean_vars = {k[:20]: (v[:100] if isinstance(v, str) else v) for k, v in body.vars.items()}
        a.result = (body.template or body.message).strip()
        a.result_vars = clean_vars if body.template else None
        a.finished_at = now()
        db.commit()
        await to_helpers(db, device, {"type": "action.result", "action": action_out(a)})
    return action_out(a)


# ------------------------------------------------------------------ pré-diagnostic
@router.get("/snapshots/{snapshot_id}/diagnosis")
def get_diagnosis(snapshot_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    s = own_snapshot(db, user, snapshot_id)
    enabled = diagnosis.enabled()
    out = {"enabled": enabled, "diagnosis": diagnosis.diagnosis_out(db.get(Diagnosis, s.id))}
    return out


@router.post("/snapshots/{snapshot_id}/diagnosis", status_code=202)
async def rerun_diagnosis(snapshot_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    s = own_snapshot(db, user, snapshot_id)
    ok, reason = ai_usage.status(db, s.device)
    if not ok:
        raise HTTPException(status.HTTP_409_CONFLICT, reason)
    limiter.check(f"diag:{user.id}", limit=10, window_s=3600)
    diagnosis.schedule(s.id)
    return {"ok": True}
