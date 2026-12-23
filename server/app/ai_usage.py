"""Usage de l'IA : quota par ordinateur, budget du jour, et coût réel de chaque analyse (réglés dans l'Administration)."""
import logging
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .app_settings import ai_limits, diagnosis_config
from .models import AIUsage, Device, now

log = logging.getLogger("helpme.ai")


def month_start(at: datetime | None = None) -> datetime:
    at = at or now()
    return at.astimezone(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def day_start(at: datetime | None = None) -> datetime:
    at = at or now()
    return at.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)


def ai_used_this_month(db: Session, device_id: str) -> int:
    return db.scalar(select(func.count()).select_from(AIUsage)
                     .where(AIUsage.device_id == device_id, AIUsage.created_at >= month_start())) or 0


def spent_since(db: Session, since: datetime) -> float:
    return float(db.scalar(select(func.coalesce(func.sum(AIUsage.cost_usd), 0.0))
                           .where(AIUsage.created_at >= since)) or 0.0)


def status(db: Session, device: Device) -> tuple[bool, str]:
    """(analyse autorisée, raison du refus en français) ; vérifié avant chaque analyse."""
    if not diagnosis_config(db)["enabled"]:
        return False, "Le pré-diagnostic n'est pas activé sur ce serveur"
    limits = ai_limits(db)
    if limits["monthly_quota"] and ai_used_this_month(db, device.id) >= limits["monthly_quota"]:
        return False, "Quota d'analyses du mois atteint pour cet ordinateur"
    if limits["daily_budget_usd"] and spent_since(db, day_start()) >= limits["daily_budget_usd"]:
        log.warning("IA : budget du jour atteint (%.2f $)", limits["daily_budget_usd"])
        return False, "Analyse automatique en pause jusqu'à demain"
    return True, ""


# Tarifs en dollars par million de tokens : entrée, sortie, lecture de cache, écriture de cache.
# Un modèle inconnu est compté au tarif le plus élevé : mieux vaut surestimer une dépense que la sous-estimer.
PRICES = {
    "claude-fable-5-2": (8.0, 40.0, 0.20, 10.0),
    "claude-opus-5-6": (4.0, 20.0, 0.20, 5.0),
    "claude-opus-5-5": (4.0, 20.0, 0.20, 5.0),
    "claude-opus-5": (5.0, 25.0, 0.50, 6.25),
    "claude-sonnet-5-6": (2.0, 10.0, 0.10, 2.5),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10, 2.5),
    "claude-sonnet-5": (2.0, 10.0, 0.20, 2.5),
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
}
UNKNOWN_PRICE = (10.0, 50.0, 1.0, 12.5)


def cost_usd(model: str, input_tokens: int, output_tokens: int, cache_read: int = 0, cache_write: int = 0) -> float:
    p_in, p_out, p_read, p_write = PRICES.get(model, UNKNOWN_PRICE)
    return (input_tokens * p_in + output_tokens * p_out + cache_read * p_read + cache_write * p_write) / 1_000_000


def record_usage(db: Session, device_id: str, snapshot_id: str, provider: str, model: str,
                 input_tokens: int = 0, output_tokens: int = 0, cache_read: int = 0, cache_write: int = 0) -> AIUsage:
    cost = cost_usd(model, input_tokens, output_tokens, cache_read, cache_write) if provider == "claude" else 0.0
    u = AIUsage(device_id=device_id, snapshot_id=snapshot_id, provider=provider, model=model[:80],
                input_tokens=input_tokens + cache_read + cache_write, output_tokens=output_tokens, cost_usd=cost)
    db.add(u)
    db.commit()
    return u


def record_analysis(db: Session, device_id: str, snapshot_id: str, provider: str, calls: list[dict]) -> AIUsage | None:
    """Une analyse = une ligne, même si un second modèle a pris le relais : les quotas comptent des analyses, le coût
    est la somme des appels, chacun au tarif de son modèle."""
    if not calls:
        return None
    parts = ("input_tokens", "output_tokens", "cache_read", "cache_write")
    cost = sum(cost_usd(c["model"], *(c.get(k, 0) for k in parts)) for c in calls) if provider == "claude" else 0.0
    models = "+".join(dict.fromkeys(c["model"].removeprefix("claude-") if len(calls) > 1 else c["model"] for c in calls))
    u = AIUsage(device_id=device_id, snapshot_id=snapshot_id, provider=provider, model=models[:80],
                input_tokens=sum(c.get("input_tokens", 0) + c.get("cache_read", 0) + c.get("cache_write", 0) for c in calls),
                output_tokens=sum(c.get("output_tokens", 0) for c in calls), cost_usd=cost)
    db.add(u)
    db.commit()
    return u
