"""Conformité : conditions acceptées, pages légales, droits RGPD (accès, effacement), durées de conservation
et information de la personne aidée."""
import io
import json
import zipfile
from datetime import timedelta

from test_flow import H, PNG_1PX, client, enroll, login  # noqa: F401


def send_snapshot(c, dev):
    auth = {"authorization": f"Bearer {dev['token']}"}
    r = c.post("/api/agent/snapshots", headers=auth, data={"meta": json.dumps({"trigger": "button"})},
               files={"screenshot": ("s.png", PNG_1PX, "image/png")})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def db_session():
    from app import db as dbm
    return next(dbm.get_db())


def test_terms_must_be_accepted_in_their_current_version(client):  # noqa: F811
    login(client)
    me = client.get("/api/me").json()
    assert me["terms_ok"] is False and me["legal_version"]
    assert client.post("/api/me/terms", json={"version": "1999-01-01"}, headers=H).status_code == 409
    assert client.post("/api/me/terms", json={"version": me["legal_version"]}).status_code == 403     # anti-CSRF
    r = client.post("/api/me/terms", json={"version": me["legal_version"]}, headers=H)
    assert r.status_code == 200 and r.json()["terms_ok"] is True
    assert client.get("/api/me/privacy").json()["terms_accepted_at"]


def test_legal_pages_follow_the_configuration(client, monkeypatch):  # noqa: F811
    for path in ("/legal/notice", "/legal/privacy", "/legal/terms"):
        r = client.get(path)
        assert r.status_code == 200 and "text/html" in r.headers["content-type"]
        assert "style=" not in r.text and "<script" not in r.text              # compatible avec la CSP
        assert "à compléter" in r.text                                          # identité non renseignée
    privacy = client.get("/legal/privacy").text
    assert "30 jours" in privacy and "hm_session" in privacy and "CNIL" in privacy

    from app import config
    monkeypatch.setenv("HELPME_LEGAL_OPERATOR", "Robin <SAS>")
    monkeypatch.setenv("HELPME_RETENTION_SNAPSHOTS_DAYS", "365")
    config.get_settings.cache_clear()
    notice = client.get("/legal/notice").text
    assert "Robin &lt;SAS&gt;" in notice                                       # échappé
    assert "1 an" in client.get("/legal/privacy").text


def test_export_contains_everything_about_the_account(client):  # noqa: F811
    login(client)
    _, dev = enroll(client)
    send_snapshot(client, dev)
    client.post(f"/api/devices/{dev['device_id']}/messages", json={"text": "Bonjour Mamie !"}, headers=H)
    r = client.get("/api/me/export")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert "attachment" in r.headers["content-disposition"] and r.headers["cache-control"] == "no-store"
    z = zipfile.ZipFile(io.BytesIO(r.content))
    data = json.loads(z.read("help-me-data.json"))
    assert data["account"]["email"] == "robin@test.local"
    assert "password_hash" not in json.dumps(data)                               # jamais le mot de passe
    comp = data["computers"][0]
    assert comp["label"] == "PC de Mamie" and len(comp["help_requests"]) == 1
    assert any(m.get("text") == "Bonjour Mamie !" for m in comp["messages"])
    assert any(n.startswith("screenshots/") for n in z.namelist())


def test_account_deletion_erases_everything_and_cuts_the_agents(client):  # noqa: F811
    from app.config import get_settings
    login(client)
    _, dev = enroll(client)
    send_snapshot(client, dev)
    shots = get_settings().snapshots_dir / dev["device_id"]
    assert any(shots.iterdir())
    assert client.request("DELETE", "/api/me", json={"password": "nope"}, headers=H).status_code == 403
    r = client.request("DELETE", "/api/me", json={"password": "correct horse battery"}, headers=H)
    assert r.status_code == 200, r.text
    assert client.get("/api/me").status_code == 401
    assert client.get("/api/agent/me", headers={"authorization": f"Bearer {dev['token']}"}).status_code == 401
    assert not shots.exists()
    from app.models import Device, Snapshot, User
    s = db_session()
    assert s.query(User).filter_by(email="robin@test.local").count() == 0
    assert s.query(Device).count() == 0 and s.query(Snapshot).count() == 0
    s.close()


def test_removing_a_computer_erases_its_screenshots(client):  # noqa: F811
    from app.config import get_settings
    login(client)
    _, dev = enroll(client)
    send_snapshot(client, dev)
    assert client.delete(f"/api/devices/{dev['device_id']}", headers=H).status_code in (200, 204)
    assert not (get_settings().snapshots_dir / dev["device_id"]).exists()
    from app.models import Snapshot
    s = db_session()
    assert s.query(Snapshot).count() == 0
    s.close()


def test_purge_applies_retention_periods(client):  # noqa: F811
    from app import compliance
    from app.config import get_settings
    from app.models import Device, Snapshot, now
    login(client)
    _, dev = enroll(client)
    old_id = send_snapshot(client, dev)
    s = db_session()
    snap = s.get(Snapshot, old_id)
    snap.created_at = now() - timedelta(days=31)
    fresh = Snapshot(device_id=dev["device_id"], trigger="button")
    s.add(fresh)
    s.commit()
    done = compliance.purge(s)
    assert done.get("snapshots") == 1
    assert s.get(Snapshot, old_id) is None and s.get(Snapshot, fresh.id) is not None
    assert not any((get_settings().snapshots_dir / dev["device_id"]).glob("*.png"))

    # un ordinateur retiré depuis longtemps disparaît complètement
    d = s.get(Device, dev["device_id"])
    d.revoked_at = now() - timedelta(days=31)
    s.commit()
    assert compliance.purge(s).get("revoked_devices") == 1
    assert s.get(Device, dev["device_id"]) is None
    s.close()


def test_assisted_person_information_is_recorded(client):  # noqa: F811
    login(client)
    code = client.post("/api/enrollments", json={"label": "PC"}, headers=H).json()["code"]
    r = client.post("/api/agent/enroll", json={"code": code, "hostname": "PC", "os": "Windows 11", "informed": True})
    from app.models import Device
    s = db_session()
    assert s.get(Device, r.json()["device_id"]).informed_at is not None
    s.close()


def test_hsts_only_in_https_production(client, monkeypatch):  # noqa: F811
    assert "strict-transport-security" not in client.get("/legal/notice").headers
    from app import config
    monkeypatch.setenv("HELPME_COOKIE_SECURE", "true")
    config.get_settings.cache_clear()
    assert "max-age=" in client.get("/legal/notice").headers["strict-transport-security"]
