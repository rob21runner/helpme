"""Choix de la base (SQLite ou PostgreSQL), et passage de l'une à l'autre."""
import pytest
from sqlalchemy import select

from test_flow import H, client, enroll, login  # noqa: F401  (fixture réutilisée)


def settings(**kw):
    from app.config import Settings
    return Settings(**{"database_url": "", **kw})


def test_sqlite_by_default():
    assert settings().db_url.get_backend_name() == "sqlite"


def test_postgres_as_soon_as_host_is_set():
    url = settings(db_host="db.exemple.fr", db_password="p@ss:/ é").db_url
    assert url.drivername == "postgresql+psycopg"
    assert (url.host, url.port, url.database, url.username, url.password) == (
        "db.exemple.fr", 5432, "helpme", "helpme", "p@ss:/ é")
    assert "p@ss" not in url.render_as_string(hide_password=True)


def test_encryption_required_unless_local():
    assert settings(db_host="db.exemple.fr").db_url.query["sslmode"] == "require"
    assert settings(database_url="postgres://u:p@db.exemple.fr/x").db_url.query["sslmode"] == "require"
    assert settings(db_host="127.0.0.1").db_url.query["sslmode"] == "prefer"
    assert settings(db_host="db", db_sslmode="disable").db_url.query["sslmode"] == "disable"
    assert settings(database_url="postgres://u:p@h/x?sslmode=verify-full").db_url.query["sslmode"] == "verify-full"


def test_provider_url_uses_our_driver():
    for scheme in ("postgres", "postgresql", "postgresql+psycopg"):
        assert settings(database_url=f"{scheme}://u:p@h/x").db_url.drivername == "postgresql+psycopg"


def test_password_without_host_is_an_error():
    with pytest.raises(RuntimeError, match="HELPME_DB_HOST"):
        settings(db_password="x").db_url


def test_unreachable_postgres_never_falls_back_to_sqlite():
    from app import db
    eng = db.make_engine(settings(db_host="127.0.0.1", db_port=1, db_password="secret-xyz").db_url)
    with pytest.raises(RuntimeError) as e:
        db.wait_ready(eng, attempts=2, delay_s=0)
    assert "Connexion impossible" in str(e.value) and "secret-xyz" not in str(e.value)


def test_nul_characters_are_harmless(client):  # noqa: F811
    login(client)
    r = client.post("/api/enrollments", json={"label": "PC\x00 bureau"}, headers=H)
    assert r.status_code < 300
    _, dev = enroll(client, "PC\x00 salon")
    assert client.get("/api/devices").json()[0]["label"] == "PC salon"
    # dans une recherche, PostgreSQL les refuse : réponse propre, jamais une erreur 500
    r = client.post("/api/auth/login", json={"email": "a\x00@test.local", "password": "x"})
    assert r.status_code in (401, 422)
    assert client.get("/healthz").status_code == 200


def _old_sqlite(path):
    """Fichier SQLite rempli, avec accents, JSON, dates et une table à laquelle il manque une colonne."""
    from sqlalchemy.engine import make_url
    from sqlalchemy.orm import Session
    from app import db
    from app.models import Device, Snapshot, User, aware
    eng = db.make_engine(make_url(f"sqlite:///{path.as_posix()}"))
    db.Base.metadata.create_all(eng)
    with Session(eng) as s:
        u = User(email="a@test.local", name="Éloïse 👵", password_hash="x")
        s.add(u)
        s.flush()
        d = Device(owner_id=u.id, label="PC", token_hash="t", ai_enabled=True)
        s.add(d)
        s.flush()
        s.add_all([Snapshot(device_id=d.id, active_window="a\x00b", data={"n": i, "é": [1, None]}) for i in range(1203)])
        s.commit()
        created = aware(u.created_at)
    with eng.begin() as c:
        c.exec_driver_sql("ALTER TABLE users DROP COLUMN locale")
    return eng, created


def test_copy_to_postgres(tmp_path, postgres):
    from app import db, db_copy
    from app.models import Device, Snapshot, User
    src, created = _old_sqlite(tmp_path / "old.db")
    db.init_db()
    done = db_copy.copy(src, db.engine())
    assert (done["users"], done["devices"], done["snapshots"]) == (1, 1, 1203)
    with db.session_scope() as s:
        u = s.scalar(select(User))
        assert (u.name, u.created_at, u.locale) == ("Éloïse 👵", created, None)
        assert s.scalar(select(Device)).ai_enabled is True
        snaps = s.scalars(select(Snapshot)).all()
        assert sorted(x.data["n"] for x in snaps) == list(range(1203))
        assert snaps[0].data["é"] == [1, None] and snaps[0].active_window == "ab"
    with pytest.raises(RuntimeError, match="déjà des données"):       # jamais deux fois
        db_copy.copy(src, db.engine())


def test_copy_is_all_or_nothing(tmp_path, postgres):
    from sqlalchemy.exc import DataError
    from app import db, db_copy
    from app.models import User
    src, _ = _old_sqlite(tmp_path / "old.db")
    with src.begin() as c:
        c.exec_driver_sql("UPDATE devices SET label = ?", ("x" * 200,))      # trop long pour PostgreSQL
    db.init_db()
    with pytest.raises(DataError):
        db_copy.copy(src, db.engine())
    with db.session_scope() as s:
        assert s.scalar(select(User)) is None


def test_missing_columns_are_added_on_postgres(postgres):
    from app import db
    db.init_db()
    with db.engine().begin() as c:
        c.exec_driver_sql("ALTER TABLE users DROP COLUMN locale")
        c.exec_driver_sql("ALTER TABLE devices DROP COLUMN informed_at")
    db.init_db()
    from sqlalchemy import inspect
    insp = inspect(db.engine())
    assert "locale" in {x["name"] for x in insp.get_columns("users")}
    col = next(x for x in insp.get_columns("devices") if x["name"] == "informed_at")
    assert col["type"].timezone


def test_postgres_restart_is_transparent(client, postgres):  # noqa: F811
    """Connexions coupées côté PostgreSQL : la demande suivante en ouvre une nouvelle, sans erreur."""
    login(client)
    from app import db
    with db.engine().connect() as c:
        c.exec_driver_sql("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                          "WHERE datname = current_database() AND pid <> pg_backend_pid()")
    assert client.get("/api/devices").status_code == 200
