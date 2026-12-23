"""Premier démarrage sans configuration : page de création du premier compte, protégée par un code."""
import re

import pytest
from fastapi.testclient import TestClient

from test_flow import H, client, login  # noqa: F401  (fixture réutilisée)

BODY = {"name": "Éloïse", "email": "Admin@Test.local", "password": "une phrase assez longue"}
PROXY = {**H, "host": "aide.exemple.fr"}


def _restart(monkeypatch, tmp_path, **env):
    from app import config, db
    from app.security import limiter
    monkeypatch.setenv("HELPME_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HELPME_SETUP_PAGE", "true")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    config.get_settings.cache_clear()
    db.reset_for_tests()
    limiter.reset()
    from app.main import app
    return TestClient(app, base_url="https://aide.exemple.fr")


@pytest.fixture(autouse=True)
def _clean():
    yield
    from app import config, db, setup
    setup._code = None
    config.get_settings.cache_clear()
    db.reset_for_tests()


def _code(caplog):
    return re.findall(r"avec ce code : (\S+)", caplog.text)[-1]


def test_first_account_from_the_page(tmp_path, monkeypatch, caplog):
    with _restart(monkeypatch, tmp_path) as c:
        assert c.get("/api/auth/options").json()["setup"] is True
        assert c.post("/api/auth/setup", json={**BODY, "code": "AAAA-AAAA"}, headers=H).status_code == 400
        assert c.post("/api/auth/setup", json={**BODY, "code": _code(caplog)}).status_code == 403     # anti-CSRF
        code = _code(caplog).lower().replace("-", " ")
        r = c.post("/api/auth/setup", json={**BODY, "code": code}, headers=H)
        assert r.status_code == 201, r.text
        assert "Secure" in r.headers["set-cookie"] and "HttpOnly" in r.headers["set-cookie"]
        me = c.get("/api/me").json()
        assert (me["name"], me["admin"]) == ("Éloïse", True)
        # une seule fois
        assert c.get("/api/auth/options").json()["setup"] is False
        assert c.post("/api/auth/setup", json={**BODY, "email": "b@test.local", "code": code}, headers=H).status_code == 404
    # après un redémarrage : l'adresse et l'administrateur sont retrouvés, la page ne revient pas
    with _restart(monkeypatch, tmp_path) as c:
        from app.config import get_settings
        assert get_settings().public_url == "https://aide.exemple.fr" and get_settings().cookie_secure
        assert c.get("/api/auth/options").json()["setup"] is False
        login(c, BODY["email"], BODY["password"])
        assert c.get("/api/me").json()["admin"] is True


def test_environment_wins(tmp_path, monkeypatch, caplog):
    env = {"HELPME_PUBLIC_URL": "https://officiel.exemple.fr", "HELPME_ADMIN_EMAILS": "chef@test.local"}
    with _restart(monkeypatch, tmp_path, **env) as c:
        assert c.post("/api/auth/setup", json={**BODY, "code": _code(caplog)}, headers=H).status_code == 201
        from app.config import get_settings
        assert get_settings().public_url == "https://officiel.exemple.fr"
        assert c.get("/api/me").json()["admin"] is False


def test_code_cannot_be_guessed(tmp_path, monkeypatch):
    with _restart(monkeypatch, tmp_path) as c:
        got = [c.post("/api/auth/setup", json={**BODY, "code": f"AAAA-AA{i:02}"}, headers=H).status_code for i in range(12)]
        assert got[:10] == [400] * 10 and got[10:] == [429, 429]


def test_never_offered_when_off_or_when_accounts_exist(client):  # noqa: F811
    assert client.get("/api/auth/options").json()["setup"] is False
    assert client.post("/api/auth/setup", json={**BODY, "code": "x"}, headers=H).status_code == 404
    from app import setup
    from app.config import get_settings
    get_settings().setup_page = True
    setup.start()
    assert not setup.pending()
