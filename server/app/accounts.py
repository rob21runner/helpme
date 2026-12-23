"""Création de comptes par l'exploitant : en ligne de commande, ou au premier démarrage d'un conteneur."""
import logging

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import session_scope
from .models import User
from .security import hash_password

log = logging.getLogger("helpme.accounts")


class AccountError(Exception):
    """Compte refusé. Message pour l'exploitant (console, journal), jamais affiché dans le dashboard."""


def check_password(password: str) -> None:
    if len(password) < 12:
        raise AccountError("Mot de passe trop court (12 caractères minimum).")


def add_user(db: Session, email: str, name: str, password: str, commit: bool = True) -> User:
    if db.scalar(select(User).where(func.lower(User.email) == email.strip().lower())):
        raise AccountError("Cet e-mail existe déjà.")
    user = User(email=email.strip(), name=name.strip(), password_hash=hash_password(password))
    db.add(user)
    if commit:
        db.commit()
    return user


def create_first_user() -> None:
    """Premier compte (HELPME_FIRST_USER_…), seulement si la base n'en contient aucun."""
    s = get_settings()
    if not s.first_user_email.strip() or not s.first_user_password:
        return
    with session_scope() as db:
        if db.scalar(select(func.count()).select_from(User)):
            return
        email = s.first_user_email.strip()
        try:
            check_password(s.first_user_password)
            add_user(db, email, s.first_user_name.strip() or email.split("@")[0], s.first_user_password)
        except AccountError as e:
            raise RuntimeError(f"Premier compte (HELPME_FIRST_USER_PASSWORD) : {e}") from None
        log.info("Premier compte créé")
