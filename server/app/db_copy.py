"""Passage de SQLite à PostgreSQL : copie toutes les données, sans rien modifier dans le fichier SQLite."""
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import func, inspect, select
from sqlalchemy.engine import Connection, Engine

from . import models  # noqa: F401  (enregistre les tables)
from .db import Base

BATCH = 500


def _clean(value):
    if isinstance(value, datetime) and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)       # SQLite rend des dates sans fuseau : elles sont en UTC
    if isinstance(value, str):
        return value.replace("\x00", "")
    return value


def _count(conn: Connection, table) -> int:
    return conn.scalar(select(func.count()).select_from(table)) or 0


def copy(source: Engine, target: Engine) -> dict[str, int]:
    """Copie en une seule transaction : tout passe, ou rien. Les tables de destination doivent exister et être vides."""
    present = inspect(source)
    done: dict[str, int] = {}
    with source.connect() as src, target.begin() as dst:
        src.exec_driver_sql("BEGIN")                    # même instantané pour toutes les tables
        filled = [t.name for t in Base.metadata.sorted_tables if _count(dst, t)]
        if filled:
            raise RuntimeError(f"La base PostgreSQL contient déjà des données ({', '.join(filled)}) : rien n'a été copié.")
        for table in Base.metadata.sorted_tables:       # tables référencées d'abord
            if not present.has_table(table.name):
                continue
            names = {c["name"] for c in present.get_columns(table.name)}
            cols = [c for c in table.columns if c.name in names]     # fichier d'une version plus ancienne
            rows = src.execute(select(*cols)).mappings()
            n = 0
            while batch := rows.fetchmany(BATCH):
                dst.execute(table.insert(), [{k: _clean(v) for k, v in r.items()} for r in batch])
                n += len(batch)
            if _count(dst, table) != n:
                raise RuntimeError(f"Copie incomplète de la table {table.name} : rien n'a été copié.")
            done[table.name] = n
    return done


def source_file(path: str, default: Path) -> Path:
    p = Path(path) if path else default
    if not p.is_file():
        raise RuntimeError(f"Fichier SQLite introuvable : {p}")
    return p
