"""Réglages globaux modifiables depuis l'administration.

Les valeurs du fichier .env (HELPME_*) servent de valeurs par défaut ; ce que l'administrateur enregistre dans le
dashboard est stocké en base et prend le pas. Les secrets (clé de l'API Anthropic) restent dans l'environnement
du serveur, jamais en base ni dans le dashboard.
"""
from urllib.parse import urlparse

from sqlalchemy.orm import Session

from .config import get_settings
from .db import session_scope
from .models import AppSetting, now

PROVIDERS = ("claude", "local")
CLAUDE_LEVELS = ("model_first", "model_complex", "model_expert")       # du plus léger au plus capable


def diagnosis_defaults() -> dict:
    s = get_settings()
    return {
        "enabled": s.diagnosis_enabled,
        "provider": s.diagnosis_provider if s.diagnosis_provider in PROVIDERS else "claude",
        "model_first": s.diagnosis_model,
        "model_complex": s.diagnosis_model_complex,
        "model_expert": s.diagnosis_model_expert,
        "local_url": s.diagnosis_local_url,
        "local_model": s.diagnosis_local_model,
    }


def diagnosis_config(db: Session | None = None) -> dict:
    def read(d: Session) -> dict:
        row = d.get(AppSetting, "diagnosis")
        # réglages enregistrés avant les trois niveaux : l'ancien modèle unique (claude_model) n'a plus d'effet
        saved = {k: v for k, v in (row.value if row else {}).items() if k != "claude_model"}
        return {**diagnosis_defaults(), **saved}
    if db is not None:
        return read(db)
    with session_scope() as d:
        return read(d)


def validate_diagnosis(cfg: dict) -> dict:
    """Valeurs nettoyées ; lève ValueError avec un message lisible."""
    provider = str(cfg.get("provider", "claude"))
    if provider not in PROVIDERS:
        raise ValueError("Fournisseur inconnu")
    models = {k: str(cfg.get(k, "")).strip() for k in CLAUDE_LEVELS}
    for name in models.values():
        if not name or len(name) > 60 or not all(c.isalnum() or c in "-._" for c in name):
            raise ValueError("Nom de modèle Claude invalide")
    local_url = str(cfg.get("local_url", "")).strip().rstrip("/")
    u = urlparse(local_url)
    if u.scheme not in ("http", "https") or not u.netloc or u.query or u.fragment or len(local_url) > 200:
        raise ValueError("Adresse du serveur local invalide (http://hôte:port)")
    local_model = str(cfg.get("local_model", "")).strip()
    if not local_model or len(local_model) > 80 or not all(c.isalnum() or c in "-._:/" for c in local_model):
        raise ValueError("Nom de modèle local invalide")
    return {"enabled": bool(cfg.get("enabled")), "provider": provider, **models,
            "local_url": local_url, "local_model": local_model}


def save_diagnosis(db: Session, cfg: dict, user_id: str) -> dict:
    clean = validate_diagnosis(cfg)
    row = db.get(AppSetting, "diagnosis")
    if row is None:
        row = AppSetting(key="diagnosis")
        db.add(row)
    row.value, row.updated_by, row.updated_at = clean, user_id, now()
    db.commit()
    return clean


# ------------------------------------------------------------------ limites du relais de connexion
RELAY_LIMITS = {"session_minutes": 1440, "monthly_hours": 744, "alert_gb": 1_000_000}      # maximum de chaque réglage


def relay_limits_defaults() -> dict:
    s = get_settings()
    out = {}
    for key in RELAY_LIMITS:
        value = getattr(s, f"relay_{key}")
        out[key] = max(0, value or 0)
    return out


def relay_limits(db: Session) -> dict:
    row = db.get(AppSetting, "relay_limits")
    return {**relay_limits_defaults(), **(row.value if row else {})}


def save_relay_limits(db: Session, cfg: dict, user_id: str) -> dict:
    clean = {key: int(cfg[key]) for key in RELAY_LIMITS}
    if any(not 0 <= clean[key] <= top for key, top in RELAY_LIMITS.items()):
        raise ValueError("Valeur invalide")
    row = db.get(AppSetting, "relay_limits")
    if row is None:
        row = AppSetting(key="relay_limits")
        db.add(row)
    row.value, row.updated_by, row.updated_at = clean, user_id, now()
    db.commit()
    return clean


# ------------------------------------------------------------------ limites de l'IA
def ai_limits_defaults() -> dict:
    s = get_settings()
    return {"monthly_quota": max(0, s.ai_monthly_quota), "daily_budget_usd": max(0.0, float(s.ai_daily_budget_usd))}


def ai_limits(db: Session | None = None) -> dict:
    def read(d: Session) -> dict:
        row = d.get(AppSetting, "ai_limits")
        return {**ai_limits_defaults(), **(row.value if row else {})}
    if db is not None:
        return read(db)
    with session_scope() as d:
        return read(d)


def save_ai_limits(db: Session, cfg: dict, user_id: str) -> dict:
    try:
        quota = int(cfg.get("monthly_quota", 0))
        budget = round(float(cfg.get("daily_budget_usd", 0)), 2)
    except (TypeError, ValueError):
        raise ValueError("Valeur invalide")
    if not 0 <= quota <= 10_000 or not 0 <= budget <= 100_000:
        raise ValueError("Valeur invalide")
    clean = {"monthly_quota": quota, "daily_budget_usd": budget}
    row = db.get(AppSetting, "ai_limits")
    if row is None:
        row = AppSetting(key="ai_limits")
        db.add(row)
    row.value, row.updated_by, row.updated_at = clean, user_id, now()
    db.commit()
    return clean
