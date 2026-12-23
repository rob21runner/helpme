"""Démarrage en conteneur : variables de la plateforme, premier compte."""
import pytest

from test_flow import client, login  # noqa: F401  (fixture réutilisée)


def test_platform_variables_are_translated():
    from app.serve import PRIVATE, translate
    env = {"APP_ENV": "test", "PORT": "8000", "DATABASE_URL": "postgresql://u:p@projects-db:5432/x",
           "APP_PUBLIC_URL": "https://essai.exemple.fr", "APP_ADMIN_EMAILS": "a@b.fr", "APP_INCONNUE": "1"}
    assert translate(env) == ["APP_INCONNUE"]
    assert env["HELPME_DATABASE_URL"] == env["DATABASE_URL"]
    assert env["HELPME_DB_SSLMODE"] == "prefer"
    assert (env["HELPME_PUBLIC_URL"], env["HELPME_ADMIN_EMAILS"]) == ("https://essai.exemple.fr", "a@b.fr")
    assert env["HELPME_COOKIE_SECURE"] == "true"
    assert env["FORWARDED_ALLOW_IPS"] == PRIVATE


def test_own_variables_win_and_nothing_is_assumed_elsewhere():
    from app.serve import translate
    env = {"DATABASE_URL": "postgresql://u:p@db/x", "APP_PUBLIC_URL": "http://a", "HELPME_PUBLIC_URL": "http://b"}
    translate(env)
    assert env["HELPME_PUBLIC_URL"] == "http://b"
    assert not {"FORWARDED_ALLOW_IPS", "HELPME_DB_SSLMODE", "HELPME_COOKIE_SECURE"} & set(env)
    env = {"DATABASE_URL": "postgresql://u:p@db/x", "HELPME_DB_HOST": "ailleurs"}
    translate(env)
    assert "HELPME_DATABASE_URL" not in env


def _first(monkeypatch, tmp_path, password):
    from app import accounts, config, db
    monkeypatch.setenv("HELPME_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HELPME_FIRST_USER_EMAIL", "premier@test.local")
    monkeypatch.setenv("HELPME_FIRST_USER_PASSWORD", password)
    config.get_settings.cache_clear()
    db.reset_for_tests()
    db.init_db()
    accounts.create_first_user()


def _users():
    from sqlalchemy import select
    from app import db
    from app.models import User
    with db.session_scope() as s:
        return [(u.email, u.name) for u in s.scalars(select(User))]


def test_first_user_is_created_once(tmp_path, monkeypatch):
    from app import accounts, config, db
    _first(monkeypatch, tmp_path, "un mot de passe long")
    accounts.create_first_user()
    assert _users() == [("premier@test.local", "premier")]
    # une autre adresse ensuite : sans effet, un compte existe déjà
    monkeypatch.setenv("HELPME_FIRST_USER_EMAIL", "autre@test.local")
    config.get_settings.cache_clear()
    accounts.create_first_user()
    assert len(_users()) == 1
    db.reset_for_tests()


def test_first_user_needs_a_long_password(tmp_path, monkeypatch):
    from app import db
    with pytest.raises(RuntimeError, match="12 caractères") as e:
        _first(monkeypatch, tmp_path, "court")
    assert "court (" in str(e.value) and _users() == []
    db.reset_for_tests()


def test_no_first_user_when_accounts_exist(client, monkeypatch):  # noqa: F811
    from app import accounts, config
    monkeypatch.setenv("HELPME_FIRST_USER_EMAIL", "premier@test.local")
    monkeypatch.setenv("HELPME_FIRST_USER_PASSWORD", "un mot de passe long")
    config.get_settings.cache_clear()
    accounts.create_first_user()
    assert "premier@test.local" not in [e for e, _ in _users()]
    login(client)


# ------------------------------------------------------------------ mise en ligne derrière un hébergeur
def test_health_reports_the_database_and_the_running_code(client, monkeypatch):  # noqa: F811
    from sqlalchemy.exc import OperationalError

    from app.main import app
    from app.db import get_db
    from app.version import build_id
    assert client.get("/healthz").json() == {"ok": True, "database": "ok", "build": build_id()}

    class Down:
        def execute(self, *_):
            raise OperationalError("SELECT 1", {}, Exception("mot-de-passe-secret"))
    app.dependency_overrides[get_db] = lambda: Down()
    try:
        r = client.get("/healthz")
    finally:
        app.dependency_overrides.pop(get_db)
    assert r.status_code == 503 and r.json()["ok"] is False and "secret" not in r.text


def test_build_id_follows_the_files(tmp_path):
    from app.version import build_id
    (tmp_path / "a.py").write_bytes(b"1")
    first = build_id.__wrapped__(tmp_path)
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "a.pyc").write_bytes(b"x")
    assert build_id.__wrapped__(tmp_path) == first
    (tmp_path / "a.py").write_bytes(b"2")
    assert build_id.__wrapped__(tmp_path) != first


@pytest.mark.parametrize("peer, header, expected", [
    ("172.68.1.2", "203.0.113.7", "203.0.113.7"),       # Cloudflare : la vraie adresse du visiteur
    ("2606:4700::1", "2001:db8::5", "2001:db8::5"),
    ("172.68.1.2", "n'importe quoi", "172.68.1.2"),
    ("172.68.1.2", None, "172.68.1.2"),
    ("198.51.100.9", "203.0.113.7", "198.51.100.9"),     # pas Cloudflare : en-tête inventé, ignoré
    ("testclient", "203.0.113.7", "testclient"),
])
def test_visitor_address_behind_cloudflare(peer, header, expected):
    from fastapi import Request

    from app.security import client_ip
    headers = [(b"cf-connecting-ip", header.encode())] if header else []
    assert client_ip(Request({"type": "http", "client": (peer, 1), "headers": headers})) == expected


def test_env_files_stay_out_of_git_and_docker():
    """Une ligne « .env » littérale après la dernière réinclusion : certains outils refusent de construire sans elle."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    lines = [x.strip() for x in (root / ".dockerignore").read_text(encoding="utf-8").splitlines()]
    assert ".env" in lines[max(i for i, x in enumerate(lines) if x.startswith("!")):]
    assert ".env" in (root / ".gitignore").read_text(encoding="utf-8").splitlines()


def test_env_example_is_valid_and_empty_of_secrets():
    from pathlib import Path

    from app.config import Settings
    path = Path(__file__).resolve().parents[2] / ".env.example"
    values = dict(x.split("=", 1) for x in path.read_text(encoding="utf-8").splitlines() if x and x[0] != "#")
    for name, value in values.items():
        assert name == "ANTHROPIC_API_KEY" or name.removeprefix("HELPME_").lower() in Settings.model_fields, name
        if name.endswith(("KEY", "SECRET", "PASSWORD")):
            assert value == "", name
    s = Settings(_env_file=path)
    assert not {"public_url", "cookie_secure", "admin_emails"} & s.model_fields_set      # laissés au premier démarrage


def test_image_files_are_readable_by_the_unprivileged_user():
    """Les sources du serveur peuvent être réservées à root : l'image doit rouvrir la lecture avant USER."""
    from pathlib import Path
    text = (Path(__file__).resolve().parents[2] / "Dockerfile").read_text(encoding="utf-8")
    fix = text.index("chmod -R a+rX,go-w /srv/server/app /srv/brand")
    assert max(text.rindex("COPY "), text.index("compileall -q app")) < fix < text.index("USER 10001:10001")
