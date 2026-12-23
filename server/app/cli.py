"""Administration en ligne de commande.

    uv run python -m app.cli create-user --email vous@exemple.fr --name "Votre nom"
    (le mot de passe est demandé, ou lu dans la variable HELPME_NEW_PASSWORD)

    uv run python -m app.cli db-check
    (quelle base est utilisée, et si la connexion fonctionne)

    uv run python -m app.cli copy-to-postgres [--from data/helpme.db]
    (serveur arrêté : copie les données de SQLite dans la base PostgreSQL configurée, qui doit être vide)
"""
import argparse
import getpass
import os
import sys

from .accounts import AccountError, add_user, check_password
from .db import init_db, session_scope


def create_user(email: str, name: str) -> None:
    password = os.environ.get("HELPME_NEW_PASSWORD") or getpass.getpass("Mot de passe : ")
    try:
        check_password(password)
        init_db()
        with session_scope() as db:
            add_user(db, email, name, password)
    except AccountError as e:
        sys.exit(str(e))
    print(f"Compte créé : {name} <{email}>")


def db_check() -> None:
    from .db import engine, wait_ready
    try:
        eng = engine()
        wait_ready(eng, attempts=1)
    except RuntimeError as e:
        sys.exit(str(e))
    with eng.connect() as conn:
        if eng.dialect.name == "postgresql":
            version = conn.exec_driver_sql("SHOW server_version").scalar()
            ssl = conn.exec_driver_sql("SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()").scalar()
            print(f"PostgreSQL {version}, connexion {'chiffrée' if ssl else 'non chiffrée'}")
        else:
            print(f"SQLite {conn.exec_driver_sql('SELECT sqlite_version()').scalar()}")
    print(eng.url.render_as_string(hide_password=True))


def copy_to_postgres(path: str) -> None:
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import SQLAlchemyError
    from .config import get_settings
    from .db import engine, make_engine
    from .db_copy import copy, source_file
    try:
        s = get_settings()
        if s.db_url.get_backend_name() != "postgresql":
            sys.exit("PostgreSQL n'est pas configuré : remplissez d'abord HELPME_DB_HOST, HELPME_DB_PASSWORD…")
        file = source_file(path, s.sqlite_file)
        init_db()
        done = copy(make_engine(make_url(f"sqlite:///{file.as_posix()}")), engine())
    except RuntimeError as e:
        sys.exit(str(e))
    except SQLAlchemyError as e:            # sans les valeurs : elles peuvent être personnelles
        sys.exit(f"Copie annulée, rien n'a été écrit : {getattr(e, 'orig', None).__class__.__name__}")
    for name, n in done.items():
        if n:
            print(f"  {name:<20} {n}")
    print(f"Copie terminée : {sum(done.values())} lignes. Le fichier {file} n'a pas été modifié.")


def main() -> None:
    p = argparse.ArgumentParser(prog="helpme")
    sub = p.add_subparsers(dest="cmd", required=True)
    cu = sub.add_parser("create-user")
    cu.add_argument("--email", required=True)
    cu.add_argument("--name", required=True)
    sub.add_parser("db-check", help="base de données utilisée, et test de connexion")
    cp = sub.add_parser("copy-to-postgres", help="copie les données de SQLite dans PostgreSQL")
    cp.add_argument("--from", dest="source", default="", metavar="FICHIER", help="data/helpme.db par défaut")
    args = p.parse_args()
    if args.cmd == "create-user":
        create_user(args.email, args.name)
    elif args.cmd == "db-check":
        db_check()
    elif args.cmd == "copy-to-postgres":
        copy_to_postgres(args.source)


if __name__ == "__main__":
    main()
