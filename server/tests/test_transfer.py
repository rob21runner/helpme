"""Changement d'aidant depuis l'ordinateur aidé, et adresse du site annoncée à l'agent."""
import pytest
from test_emails import mails  # noqa: F401
from test_flow import H, PNG_1PX, client, enroll, login  # noqa: F401


def code_from(c, email, pw, label="PC de Mamie chez Other"):
    c.cookies.clear()
    login(c, email, pw)
    r = c.post("/api/enrollments", json={"label": label}, headers=H)
    assert r.status_code == 200, r.text
    return r.json()["code"]


def other_code(c, **kw):
    return code_from(c, "other@test.local", "another password!", **kw)


def bearer(dev):
    return {"authorization": f"Bearer {dev['token']}"}


def test_transfer_moves_the_computer_and_erases_the_past(client, mails):  # noqa: F811
    login(client)
    _, dev = enroll(client)
    auth = bearer(dev)
    snap = client.post("/api/agent/snapshots", headers=auth, data={"meta": "{}"},
                       files={"screenshot": ("s.png", PNG_1PX, "image/png")}).json()
    client.post("/api/agent/messages", json={"text": "Secret pour Robin"}, headers=auth)
    invite = client.post(f"/api/devices/{dev['device_id']}/invites", json={}, headers=H).json()["path"].split("/")[-1]
    code = other_code(client)

    # aperçu : à qui est ce code, sans rien changer
    p = client.post("/api/agent/transfer/preview", json={"code": code}, headers=auth)
    assert p.json() == {"current": "Robin", "new": "Other", "same": False}
    assert client.get("/api/devices").json() == []

    r = client.post("/api/agent/transfer", json={"code": code}, headers=auth)
    assert r.status_code == 200 and r.json()["helper_name"] == "Other"
    # même identifiant et même jeton : l'ordinateur n'a rien à réinstaller
    assert client.get("/api/agent/me", headers=auth).json()["device_id"] == dev["device_id"]
    (d,) = client.get("/api/devices").json()
    assert d["id"] == dev["device_id"] and d["label"] == "PC de Mamie chez Other" and d["last_snapshot"] is None
    assert client.get(f"/api/devices/{d['id']}/snapshots").json() == []
    assert client.get(f"/api/snapshots/{snap['id']}").status_code == 404
    assert client.get("/api/agent/messages", headers=auth).json() == []
    assert client.get(f"/api/invites/{invite}").status_code == 404           # lien de l'ancien aidant : mort
    # réponse perdue, demande renvoyée : même résultat, un seul e-mail
    assert client.post("/api/agent/transfer", json={"code": code}, headers=auth).status_code == 200
    ((to, subject, body),) = mails
    assert to == "robin@test.local" and "PC de Mamie" in body and "Other" in body

    client.cookies.clear()
    login(client)
    assert client.get("/api/devices").json() == []
    assert client.get(f"/api/devices/{dev['device_id']}/snapshots").status_code == 404


def test_invited_helpers_lose_access_too(client):  # noqa: F811
    login(client)
    _, dev = enroll(client)
    from app import db as dbm
    from app.models import DeviceMember, User
    s = next(dbm.get_db())
    guest = User(email="guest@test.local", name="Guest", password_hash=s.query(User).first().password_hash)
    s.add(guest)
    s.flush()
    s.add(DeviceMember(device_id=dev["device_id"], user_id=guest.id, added_by=guest.id))
    s.commit()
    assert client.post("/api/agent/transfer", json={"code": other_code(client)}, headers=bearer(dev)).status_code == 200
    assert s.query(DeviceMember).count() == 0
    s.close()


def test_own_code_bad_code_and_no_token(client):  # noqa: F811
    login(client)
    _, dev = enroll(client)
    auth = bearer(dev)
    code = client.post("/api/enrollments", json={"label": "Encore"}, headers=H).json()["code"]
    assert client.post("/api/agent/transfer/preview", json={"code": code}, headers=auth).json()["same"] is True
    assert client.post("/api/agent/transfer", json={"code": code}, headers=auth).json()["label"] == "PC de Mamie"
    for path in ("transfer", "transfer/preview"):
        assert client.post(f"/api/agent/{path}", json={"code": "AAAA-AAAA"}, headers=auth).status_code == 400
        assert client.post(f"/api/agent/{path}", json={"code": code}).status_code == 401


def test_a_used_code_of_someone_else_moves_nothing(client):  # noqa: F811
    login(client)
    _, dev = enroll(client)
    code = other_code(client)
    assert client.post("/api/agent/enroll", json={"code": code}).status_code == 200
    assert client.post("/api/agent/transfer", json={"code": code}, headers=bearer(dev)).status_code == 400
    assert client.get("/api/agent/me", headers=bearer(dev)).json()["helper_name"] == "Robin"


@pytest.mark.parametrize("url", ["https://nouvelle-adresse.fr"])
def test_the_agent_learns_the_current_address(client, monkeypatch, url):  # noqa: F811
    login(client)
    _, dev = enroll(client)
    from app import config
    monkeypatch.setenv("HELPME_PUBLIC_URL", url)
    config.get_settings.cache_clear()
    assert client.get("/api/agent/me", headers=bearer(dev)).json()["server_url"] == url
