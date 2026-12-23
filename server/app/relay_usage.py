"""Usage du relais de connexion (relay.py) : mesure par aidant, plafond du mois, suspension et alertes.

Le relais coûte à l'exploitant ce qui y passe ; une connexion directe ne lui coûte rien et n'est ni comptée ni limitée.
Trois réglages dans l'Administration : durée d'une prise en main relayée, temps relayé par aidant et par mois, volume total
qui déclenche une alerte. Un aidant suspendu, ou au bout de son temps, garde les connexions directes.
"""
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import channels
from .app_settings import relay_limits
from .models import AppSetting, RelayUsage, User, now

KEEP_MONTHS = 13            # le mois en cours et une année pleine, pour comparer
NEAR = 0.8                  # première alerte, avant que l'aidant ne soit limité
MIN_SESSION_S = 600         # il reste deux minutes ce mois-ci : on ne coupe pas une aide à peine commencée
GB = 1_000_000_000
ACCESS = ("auto", "always", "blocked")


def this_month() -> str:
    return now().strftime("%Y-%m")


def oldest_month() -> str:
    t = now()
    n = t.year * 12 + t.month - 1 - KEEP_MONTHS
    return f"{n // 12:04d}-{n % 12 + 1:02d}"


def of(db: Session, user_id: str, month: str | None = None) -> RelayUsage:
    """Usage du mois ; une ligne vide, non enregistrée, si l'aidant n'a rien relayé."""
    return (db.get(RelayUsage, (user_id, month or this_month()))
            or RelayUsage(user_id=user_id, month=month or this_month(), sessions=0, seconds=0, bytes=0))


def state(db: Session, user: User) -> str:
    """« ok », « blocked » (suspendu par l'administrateur) ou « month » (temps du mois épuisé)."""
    if user.relay_access == "blocked":
        return "blocked"
    hours = relay_limits(db)["monthly_hours"]
    if user.relay_access != "always" and hours and of(db, user.id).seconds >= hours * 3600:
        return "month"
    return "ok"


def session_limit_s(db: Session, user: User) -> int:
    """Durée maximale, en secondes, d'une prise en main relayée qui commence maintenant ; 0 : sans limite."""
    limits = relay_limits(db)
    caps = [limits["session_minutes"] * 60] if limits["session_minutes"] else []
    if limits["monthly_hours"] and user.relay_access != "always":
        caps.append(max(MIN_SESSION_S, limits["monthly_hours"] * 3600 - of(db, user.id).seconds))
    return min(caps, default=0)


def total(db: Session, month: str | None = None) -> dict:
    row = db.execute(select(func.count(), func.coalesce(func.sum(RelayUsage.sessions), 0),
                            func.coalesce(func.sum(RelayUsage.seconds), 0), func.coalesce(func.sum(RelayUsage.bytes), 0))
                     .where(RelayUsage.month == (month or this_month()))).one()
    return dict(zip(("users", "sessions", "seconds", "bytes"), map(int, row)))


def top(db: Session, limit: int = 5) -> list[tuple[User, RelayUsage]]:
    return [tuple(r) for r in db.execute(
        select(User, RelayUsage).join(RelayUsage, RelayUsage.user_id == User.id).where(RelayUsage.month == this_month())
        .order_by(RelayUsage.seconds.desc(), User.id).limit(limit))]


def add(db: Session, user_id: str, seconds: int, size: int, first: bool) -> None:
    """Ajoute ce qui vient de passer par le relais, puis prévient l'administrateur si un seuil est franchi."""
    user = db.get(User, user_id)
    if user is None:                    # compte supprimé pendant la prise en main
        return
    row = of(db, user_id)
    row.sessions += int(first)
    row.seconds += seconds
    row.bytes += size
    db.add(row)
    db.commit()
    _alert(db, user, row)


def _alert(db: Session, user: User, row: RelayUsage) -> None:
    """Chaque alerte part une fois par mois et par seuil. Elle ne nomme personne : Discord n'a pas à connaître un client."""
    limits = relay_limits(db)
    found = []
    if limits["monthly_hours"] and user.relay_access is None:
        cap = limits["monthly_hours"] * 3600
        if row.seconds >= cap:
            found.append(("relay_limit", f"{user.id}:{cap}:limit", ""))
        elif row.seconds >= cap * NEAR:
            found.append(("relay_near", f"{user.id}:{cap}:near", ""))
    if limits["alert_gb"] and total(db)["bytes"] >= limits["alert_gb"] * GB:
        found.append(("relay_total", f"total:{limits['alert_gb']}", str(limits["alert_gb"])))
    if not found:
        return
    log = db.get(AppSetting, "relay_alerts") or AppSetting(key="relay_alerts", value={})
    sent = log.value.get("sent", []) if log.value.get("month") == row.month else []
    new = [f for f in found if f[1] not in sent]
    if not new:
        return
    log.value = {"month": row.month, "sent": [*sent, *(key for _, key, _ in new)]}
    db.add(log)
    db.commit()
    for kind, _, amount in new:
        channels.notify_admins(db, kind, amount)
