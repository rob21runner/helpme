import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, event
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings

log = logging.getLogger("helpme.db")


class Base(DeclarativeBase):
    pass


_engine: Engine | None = None
_SessionLocal: sessionmaker | None = None


def make_engine(url: URL) -> Engine:
    if url.get_backend_name() == "postgresql":
        return create_engine(
            url, pool_size=10, max_overflow=20,
            pool_pre_ping=True,                 # PostgreSQL redémarré : la connexion morte est remplacée sans erreur
            pool_recycle=1800,
            connect_args={"connect_timeout": 10, "application_name": "helpme",
                          "options": "-c timezone=UTC"})   # dates rendues en UTC, comme avec SQLite
    if url.get_backend_name() != "sqlite":
        raise RuntimeError(f"Base de données non prise en charge : {url.get_backend_name()} (SQLite ou PostgreSQL)")
    eng = create_engine(url, connect_args={"check_same_thread": False})

    @event.listens_for(eng, "connect")
    def _pragmas(dbapi_conn, _):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=15000")     # base occupée (sauvegarde, purge) : on attend, sans erreur
        cur.execute("PRAGMA journal_mode=WAL")
        cur.close()
    return eng


def engine() -> Engine:
    global _engine, _SessionLocal
    if _engine is None:
        _engine = make_engine(get_settings().db_url)
        _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False)
        event.listen(_SessionLocal, "before_flush", _strip_nul)
    return _engine


def _strip_nul(session: Session, _ctx, _instances) -> None:
    """PostgreSQL refuse le caractère nul dans un texte (SQLite l'accepte) : un titre de fenêtre qui en contient
    ne doit pas faire perdre une demande d'aide."""
    for obj in (*session.new, *session.dirty):
        for key, value in list(vars(obj).items()):
            if isinstance(value, str) and "\x00" in value:
                setattr(obj, key, value.replace("\x00", ""))


def wait_ready(eng: Engine, attempts: int = 10, delay_s: float = 2) -> None:
    """Au démarrage de la machine, PostgreSQL peut arriver après nous : on l'attend un peu, puis on échoue avec
    un message clair (sans mot de passe)."""
    for i in range(attempts):
        try:
            with eng.connect():
                return
        except OperationalError as e:
            reason = str(e.orig).strip()
            if i + 1 < attempts:
                log.warning("Base de données injoignable, nouvel essai : %s", reason)
                time.sleep(delay_s)
    raise RuntimeError(f"Connexion impossible à la base {eng.url.render_as_string(hide_password=True)} : {reason}")


def init_db() -> None:
    from . import models  # noqa: F401  (enregistre les tables)
    eng = engine()
    if eng.dialect.name == "postgresql":
        wait_ready(eng)
    log.info("Base de données : %s", eng.url.render_as_string(hide_password=True))
    Base.metadata.create_all(eng)
    add_missing_columns()


def add_missing_columns() -> None:
    """Migration minimale : ajoute les colonnes facultatives apparues depuis la création d'une table.

    create_all ne modifie pas une table existante ; une colonne nullable sans valeur par défaut côté base peut être
    ajoutée sans risque. Toute autre évolution demandera une vraie migration.
    """
    from sqlalchemy import inspect, text
    eng = engine()
    insp = inspect(eng)
    with eng.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            present = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in present:
                    continue
                if not col.nullable:
                    raise RuntimeError(f"Colonne obligatoire {table.name}.{col.name} absente : migration nécessaire")
                ddl = col.type.compile(dialect=eng.dialect)
                conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {ddl}'))


def get_db() -> Iterator[Session]:
    engine()
    db = _SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def session_scope() -> Iterator[Session]:
    """Session hors requête HTTP (tâches de fond)."""
    engine()
    db = _SessionLocal()
    try:
        yield db
    finally:
        db.close()


def reset_for_tests() -> None:
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _SessionLocal = None
