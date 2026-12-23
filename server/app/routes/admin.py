"""Administration du service (réservée aux e-mails listés dans HELPME_ADMIN_EMAILS)."""
import os
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from sqlalchemy import func, select

from .. import ai_usage, diagnosis, relay
from ..app_settings import (RELAY_LIMITS, ai_limits, diagnosis_config, relay_limits, save_ai_limits, save_diagnosis,
                            save_relay_limits, validate_diagnosis)
from ..config import get_settings
from ..db import get_db
from ..models import AIUsage, AppSetting, Device, Diagnosis, User, now
from ..realtime import hub
from ..security import current_user, limiter

router = APIRouter(prefix="/api/admin", tags=["admin"])


def require_admin(user: User = Depends(current_user)) -> User:
    if not get_settings().is_admin(user.email):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Réservé à l'administrateur")
    return user


def anthropic_credentials() -> str:
    """Comment le serveur s'identifie auprès de l'API Anthropic (sans jamais montrer la valeur)."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "Clé d'API dans l'environnement du serveur"
    if os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return "Jeton dans l'environnement du serveur"
    if os.environ.get("ANTHROPIC_PROFILE") or os.path.isdir(os.path.expanduser("~/.config/anthropic")):
        return "Profil « ant auth login » (à confirmer avec « Tester »)"
    return ""


def ai_costs(db: Session) -> dict:
    """Dépense réelle de l'IA (tarifs appliqués aux tokens facturés) : jour, mois, et ordinateurs les plus coûteux."""
    month = ai_usage.month_start()
    rows = db.execute(select(AIUsage.device_id, func.count(), func.sum(AIUsage.cost_usd))
                      .where(AIUsage.created_at >= month).group_by(AIUsage.device_id)
                      .order_by(func.sum(AIUsage.cost_usd).desc()).limit(5)).all()
    top = []
    for device_id, n, cost in rows:
        d = db.get(Device, device_id) if device_id else None
        top.append({"label": d.label if d else "—", "owner": d.owner.name if d else "—",
                    "analyses": n, "cost_usd": round(cost or 0, 4)})
    n_month = db.scalar(select(func.count()).select_from(AIUsage).where(AIUsage.created_at >= month)) or 0
    spent = ai_usage.spent_since(db, month)
    return {
        "today_usd": round(ai_usage.spent_since(db, ai_usage.day_start()), 4),
        "month_usd": round(spent, 4),
        "analyses_month": n_month,
        "avg_usd": round(spent / n_month, 4) if n_month else 0,
        "top_devices": top,
    }


@router.get("/settings")
def get_admin_settings(user: User = Depends(require_admin), db: Session = Depends(get_db)):
    row = db.get(AppSetting, "diagnosis")
    since = now() - timedelta(days=30)
    s = get_settings()
    return {
        "ai_limits": ai_limits(db),
        "ai_costs": ai_costs(db),
        "relay": {"kind": relay.kind(), "limits": relay_limits(db)},
        "legal_missing": s.legal_missing,         # identité de l'exploitant à renseigner (pages légales)
        "diagnosis": diagnosis_config(db),
        "diagnosis_updated_at": row.updated_at.isoformat() if row else None,
        "anthropic_credentials": anthropic_credentials(),
        "stats": {
            "users": db.query(User).count(),
            "devices": db.query(Device).filter(Device.revoked_at.is_(None)).count(),
            "online": sum(1 for d in db.query(Device.id).filter(Device.revoked_at.is_(None)) if hub.is_online(d.id)),
            "diagnoses_30d": db.query(Diagnosis).filter(Diagnosis.created_at >= since).count(),
            "diagnoses_failed_30d": db.query(Diagnosis).filter(Diagnosis.created_at >= since,
                                                               Diagnosis.state == "failed").count(),
        },
    }


class DiagnosisIn(BaseModel):
    enabled: bool
    provider: str = Field(max_length=10)
    model_first: str = Field(max_length=60)
    model_complex: str = Field(max_length=60)
    model_expert: str = Field(max_length=60)
    local_url: str = Field(max_length=200)
    local_model: str = Field(max_length=80)


@router.put("/settings/diagnosis")
def put_diagnosis(body: DiagnosisIn, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    try:
        return save_diagnosis(db, body.model_dump(), user.id)
    except ValueError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(e))


@router.post("/diagnosis/test")
async def test_diagnosis(body: DiagnosisIn, user: User = Depends(require_admin)):
    """Teste les réglages saisis (même non enregistrés) sans lancer d'analyse."""
    limiter.check(f"admin-test:{user.id}", limit=20, window_s=600)
    try:
        cfg = validate_diagnosis(body.model_dump())
    except ValueError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(e))
    ok, template, params = await diagnosis.test_connection(cfg)
    return {"ok": ok, "message": template.format(**params), "template": template, "vars": params}


class AiLimitsIn(BaseModel):
    monthly_quota: int = Field(ge=0, le=10_000)
    daily_budget_usd: float = Field(ge=0, le=100_000)


@router.put("/settings/ai-limits")
def put_ai_limits(body: AiLimitsIn, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    try:
        return save_ai_limits(db, body.model_dump(), user.id)
    except ValueError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(e))


class RelayLimitsIn(BaseModel):
    session_minutes: int = Field(ge=0, le=RELAY_LIMITS["session_minutes"])
    monthly_hours: int = Field(ge=0, le=RELAY_LIMITS["monthly_hours"])
    alert_gb: int = Field(ge=0, le=RELAY_LIMITS["alert_gb"])


@router.put("/settings/relay-limits")
def put_relay_limits(body: RelayLimitsIn, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    return save_relay_limits(db, body.model_dump(), user.id)
