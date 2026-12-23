"""Premier démarrage sans configuration (HELPME_SETUP_PAGE=true) : la page de connexion propose de créer le premier
compte, qui devient administrateur. Un code écrit dans le journal prouve que la personne gère bien ce serveur :
sans lui, le premier venu pourrait se l'approprier. L'adresse publique est celle où la page a été ouverte."""
import hmac
import logging
import threading

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .accounts import add_user
from .config import get_settings
from .db import session_scope
from .models import AppSetting, User
from .security import new_enrollment_code, normalize_code

log = logging.getLogger("helpme.setup")
KEY = "instance"
_lock = threading.Lock()
_code: str | None = None          # en mémoire seulement : un nouveau à chaque démarrage


def pending() -> bool:
    return _code is not None


def _apply(value: dict) -> None:
    """Complète les réglages, sans jamais remplacer une valeur donnée par l'environnement."""
    s = get_settings()
    given = set(s.model_fields_set)
    url = value.get("public_url", "")
    if url and "public_url" not in given:
        s.public_url = url
    if url.startswith("https://") and "cookie_secure" not in given:
        s.cookie_secure = True
    if value.get("admin_email") and "admin_emails" not in given:
        s.admin_emails = value["admin_email"]


def start() -> None:
    global _code
    _code = None
    if not get_settings().setup_page:
        return
    with session_scope() as db:
        saved = db.get(AppSetting, KEY)
        if saved is not None:
            _apply(saved.value)
        if db.scalar(select(func.count()).select_from(User)):
            return
    _code = new_enrollment_code()
    log.warning("Premier démarrage : ouvrez l'adresse de Help Me et créez votre compte avec ce code : %s", _code)


def finish(db: Session, code: str, email: str, name: str, password: str, public_url: str) -> User | None:
    """Crée le premier compte ; None si le code est faux ou si c'est déjà fait."""
    global _code
    with _lock:                    # deux envois simultanés : un seul compte
        if _code is None or not hmac.compare_digest(normalize_code(code).encode(), _code.encode()):
            return None
        user = add_user(db, email, name, password, commit=False)
        db.flush()
        value = {"public_url": public_url, "admin_email": user.email}
        db.merge(AppSetting(key=KEY, value=value, updated_by=user.id))
        db.commit()
        _code = None
        _apply(value)
    log.info("Premier compte créé, adresse publique : %s", public_url)
    return user
