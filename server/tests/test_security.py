"""Correctifs de l'audit de sécurité : chaque test reproduit l'attaque et vérifie qu'elle échoue."""
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from test_flow import H, client, enroll, login  # noqa: F401

from app.security import SESSION_COOKIE


# ------------------------------------------------------------------ taille des requêtes
def test_oversized_bodies_are_refused_before_being_read(client, monkeypatch):  # noqa: F811
    from app import config
    monkeypatch.setenv("HELPME_MAX_BODY_BYTES", "2000")
    config.get_settings.cache_clear()
    big = b'{"email": "a@b.c", "password": "' + b"x" * 5000 + b'"}'
    r = client.post("/api/auth/login", content=big, headers={"content-type": "application/json"})
    assert r.status_code == 413 and r.json()["detail"] == "Fichier trop volumineux"

    # sans longueur annoncée (envoi par morceaux) : compté au fil de la lecture
    def chunks():
        for _ in range(10):
            yield b"x" * 500
    r = client.post("/api/auth/login", content=chunks(), headers={"content-type": "application/json"})
    assert r.status_code == 413

    r = client.post("/api/auth/login", content=b"{}", headers={"content-type": "application/json",
                                                                "content-length": "abc"})
    assert r.status_code == 400
    # une requête normale passe toujours
    assert client.post("/api/auth/login", json={"email": "robin@test.local",
                                                "password": "correct horse battery"}).status_code == 200


# ------------------------------------------------------------------ inscription par invitation
def test_invite_cannot_create_an_account_for_someone_elses_address(client, monkeypatch):  # noqa: F811
    """Avant : un lien d'invitation créait un compte sans vérifier l'adresse (une adresse administrateur,
    ou celle d'une personne qui se connecterait plus tard avec Google, reliée à ce compte piégé)."""
    from app import config, mailer
    sent = []

    async def fake_send(to, subject, body):
        sent.append(to)
        return True
    monkeypatch.setattr(mailer, "send", fake_send)
    monkeypatch.setenv("HELPME_ADMIN_EMAILS", "boss@test.local")
    config.get_settings.cache_clear()
    login(client)
    _, dev = enroll(client)
    token = client.post(f"/api/devices/{dev['device_id']}/invites", json={}, headers=H).json()["url"].split("#/invite/")[1]
    client.post("/api/auth/logout", headers=H)

    r = client.post(f"/api/invites/{token}/register", headers=H, json={
        "name": "Pirate", "email": "boss@test.local", "password": "pirate password", "accept_terms": True})
    assert r.status_code == 202
    assert client.get("/api/me").status_code == 401           # pas de session, pas de compte
    assert sent == ["boss@test.local"]                         # le lien part chez le vrai titulaire de l'adresse
    from app import db as dbm
    from app.models import User
    s = next(dbm.get_db())
    assert s.query(User).filter_by(email="boss@test.local").count() == 0
    s.close()


# ------------------------------------------------------------------ fin d'accès = fin de la prise de contrôle
class _As:
    """Un second compte sur le même client de test (même boucle d'événements que l'ordinateur et le propriétaire :
    deux TestClient ont chacun la leur, et un message ne passe pas de l'une à l'autre). Chaque requête porte le
    cookie de session de ce compte, prioritaire sur celui du propriétaire."""

    def __init__(self, c, cookie: str):
        self.c, self.h = c, {**H, "cookie": f"{SESSION_COOKIE}={cookie}"}

    def __getattr__(self, verb):
        if verb == "websocket_connect":
            return lambda url: self.c.websocket_connect(url, headers={"cookie": self.h["cookie"]})
        return lambda url, **kw: getattr(self.c, verb)(url, **{**kw, "headers": {**self.h, **kw.get("headers", {})}})

    def close(self):
        pass


def _helper_on_device(client):  # noqa: F811
    """Robin invite Other sur son ordinateur ; renvoie (appareil, accès d'Other, id d'Other)."""
    login(client)
    _, dev = enroll(client)
    token = client.post(f"/api/devices/{dev['device_id']}/invites", json={}, headers=H).json()["url"].split("#/invite/")[1]
    login(client, "other@test.local", "another password!")
    other = _As(client, client.cookies.get(SESSION_COOKIE))
    assert other.post(f"/api/invites/{token}/accept").status_code == 200
    other_id = other.get("/api/me").json()["id"]
    login(client)                                   # le client redevient Robin
    return dev, other, other_id


def test_removing_a_helper_ends_their_remote_control(client):  # noqa: F811
    dev, other, other_id = _helper_on_device(client)
    with client.websocket_connect("/ws/agent", headers={"authorization": f"Bearer {dev['token']}"}) as ag, \
            other.websocket_connect("/ws/dashboard") as helper:
        helper.send_json({"type": "control.request", "device_id": dev["device_id"]})
        sid = ag.receive_json()["session"]
        assert helper.receive_json()["type"] == "control.pending"
        ag.send_json({"type": "control.answer", "session": sid, "accepted": True})
        assert helper.receive_json()["accepted"] is True

        r = client.delete(f"/api/devices/{dev['device_id']}/members/{other_id}", headers=H)
        assert r.status_code == 200
        ended = ag.receive_json()                         # l'ordinateur coupe la session tout de suite
        assert ended["type"] == "control.ended" and ended["reason"] == "access_removed"
        msgs = [helper.receive_json() for _ in range(2)]
        assert {m["type"] for m in msgs} >= {"control.ended", "device.removed"}


def test_logout_closes_the_realtime_connection(client):  # noqa: F811
    login(client)
    with client.websocket_connect("/ws/dashboard") as dash:
        assert client.post("/api/auth/logout", headers=H).status_code == 200
        with pytest.raises(WebSocketDisconnect):
            dash.receive_json()


# ------------------------------------------------------------------ bouclier anti-arnaque
def test_invited_helper_cannot_silence_the_scam_shield(client):  # noqa: F811
    dev, other, _ = _helper_on_device(client)
    did = dev["device_id"]
    assert other.put(f"/api/devices/{did}/allowed-tools", json={"allowed_tools": ["anydesk"]},
                     headers=H).status_code == 403
    auth = {"authorization": f"Bearer {dev['token']}"}
    r = client.post("/api/agent/alerts", headers=auth, json={"kind": "remote_tool", "tool": "anydesk.exe",
                                                             "title": "AnyDesk"})
    assert r.status_code in (200, 201), r.text
    alert = client.get(f"/api/devices/{did}/alerts").json()["alerts"][0]
    assert other.post(f"/api/alerts/{alert['id']}/seen", json={"allow_tool": True}, headers=H).status_code == 403
    assert other.post(f"/api/alerts/{alert['id']}/seen", json={}, headers=H).status_code == 200   # « vu » reste permis
    assert client.get(f"/api/devices/{did}/alerts").json()["allowed_tools"] == []
    # le propriétaire, lui, peut
    assert client.put(f"/api/devices/{did}/allowed-tools", json={"allowed_tools": ["anydesk"]},
                      headers=H).json() == {"allowed_tools": ["anydesk"]}
    other.close()


# ------------------------------------------------------------------ codes à usage unique


def test_a_stale_invite_cannot_be_used_twice(client):  # noqa: F811
    """Deux ouvertures simultanées du lien : la seconde trouve l'invitation déjà prise."""
    import asyncio

    from app import db as dbm
    from app.models import DeviceInvite, User
    from app.routes.sharing import _join
    login(client)
    _, dev = enroll(client)
    client.post(f"/api/devices/{dev['device_id']}/invites", json={}, headers=H)
    s1, s2 = next(dbm.get_db()), next(dbm.get_db())
    inv1, inv2 = s1.query(DeviceInvite).one(), s2.query(DeviceInvite).one()     # toutes deux lues « libres »
    other = s1.query(User).filter_by(email="other@test.local").one()
    asyncio.run(_join(s1, inv1, other))
    with pytest.raises(Exception) as e:
        asyncio.run(_join(s2, inv2, s2.get(User, other.id)))
    assert getattr(e.value, "status_code", None) == 404
    s1.close()
    s2.close()


def test_api_docs_are_closed_and_csp_is_strict(client):  # noqa: F811
    assert client.get("/api/docs").status_code == 404
    assert client.get("/api/openapi.json").status_code == 404 and client.get("/openapi.json").status_code == 404
    csp = client.get("/login").headers["content-security-policy"]
    assert "connect-src 'self' ws://" in csp and " ws: " not in csp and "wss:;" not in csp
    assert "object-src 'none'" in csp and "form-action 'self'" in csp


def test_login_is_limited_per_account_across_addresses(client):  # noqa: F811
    from app.security import limiter
    limiter._hits.clear()
    for _ in range(10):     # dix essais, chacun depuis une autre adresse
        r = client.post("/api/auth/login", json={"email": " Robin@test.local", "password": "nope"})
        assert r.status_code == 401
        limiter._hits.pop("login:testclient", None)      # chaque essai vient d'une autre adresse IP
    r = client.post("/api/auth/login", json={"email": "robin@test.local", "password": "correct horse battery"})
    assert r.status_code == 429       # même le bon mot de passe attend : le compte est protégé, pas l'adresse
    limiter._hits.clear()
