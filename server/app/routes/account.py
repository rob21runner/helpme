"""Compte de l'aidant : conditions acceptées, export de ses données, suppression du compte (RGPD)."""
import logging

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import channels, compliance, emails
from ..control import control
from ..db import get_db
from ..models import User, now
from ..realtime import hub
from ..security import SESSION_COOKIE, current_user, limiter, verify_password
from .auth import user_out

log = logging.getLogger("helpme.account")
router = APIRouter(prefix="/api", tags=["account"])


class TermsIn(BaseModel):
    version: str = Field(max_length=20)


@router.post("/me/terms")
def accept_terms(body: TermsIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """L'aidant accepte la version en vigueur des CGU et de la politique de confidentialité."""
    if body.version != compliance.LEGAL_VERSION:
        raise HTTPException(status.HTTP_409_CONFLICT, "Les conditions ont changé : rechargez la page")
    user.terms_version, user.terms_accepted_at = compliance.LEGAL_VERSION, now()
    db.merge(user)
    db.commit()
    return user_out(user)


@router.get("/me/privacy")
def privacy_info(user: User = Depends(current_user)):
    """Durées de conservation en vigueur et date d'acceptation des conditions (page « Mon compte »)."""
    from ..config import get_settings
    s = get_settings()
    return {
        "retention": {"snapshots": s.retention_snapshots_days, "messages": s.retention_messages_days,
                      "alerts": s.retention_alerts_days, "logs": s.retention_logs_days},
        "terms_version": user.terms_version,
        "terms_accepted_at": user.terms_accepted_at.isoformat() if user.terms_accepted_at else None,
    }


@router.get("/me/export")
def export_data(user: User = Depends(current_user), db: Session = Depends(get_db)):
    limiter.check(f"export:{user.id}", limit=5, window_s=3600)
    data = compliance.export_zip(db, user)
    return Response(data, media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="help-me-{now():%Y-%m-%d}.zip"',
        "Cache-Control": "no-store"})


class DeleteIn(BaseModel):
    password: str = Field(default="", max_length=256)
    email: str = Field(default="", max_length=254)    # compte sans mot de passe


@router.delete("/me")
async def delete_account(body: DeleteIn, request: Request, response: Response, tasks: BackgroundTasks,
                         user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Supprime le compte, ses ordinateurs et leurs données."""
    limiter.check(f"delete:{user.id}", limit=5, window_s=3600)
    if user.password_hash:
        if not verify_password(user.password_hash, body.password):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Mot de passe incorrect")
    elif body.email.strip().lower() != user.email.lower():
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Adresse e-mail incorrecte")
    user_id = user.id
    goodbye = (user.email, user.locale, user.name)            # après l'effacement, plus rien de tout cela n'existe
    webhooks = channels.managed_webhooks(db, user)
    removed = compliance.erase_account(db, user)
    for device_id in removed:
        await hub.kick_agent(device_id)
        await control.agent_closed(device_id)
    await control.end_for_user(user_id)                 # aide en cours sur l'ordinateur d'un autre
    await hub.close_dashboards(user_id)
    log.info("compte supprimé à la demande de l'utilisateur (%d ordinateurs)", len(removed))
    response.delete_cookie(SESSION_COOKIE, path="/")
    tasks.add_task(emails.send, "account_deleted", *goodbye)
    for target, secret in webhooks:
        tasks.add_task(channels.forget_webhook, target, secret)
    return {"ok": True}
