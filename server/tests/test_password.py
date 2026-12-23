"""Mot de passe : changement depuis le compte, lien « oublié » à usage unique, sessions fermées."""
import re

from test_flow import H, client, login  # noqa: F401

PW = "correct horse battery"


def _mails(monkeypatch):
    from app import mailer
    sent = []

    async def fake(to, subject, body):
        sent.append((to, subject, body))
        return True
    monkeypatch.setattr(mailer, "send", fake)
    return sent


def _other_session(c):
    """Une deuxième session du même compte (un autre appareil)."""
    r = c.post("/api/auth/login", json={"email": "robin@test.local", "password": PW})
    token = r.cookies.get("hm_session") or c.cookies.get("hm_session")
    return token


def test_change_password_needs_the_current_one_and_signs_out_other_devices(client, monkeypatch):  # noqa: F811
    sent = _mails(monkeypatch)
    other = _other_session(client)
    assert client.get("/api/me", headers={"cookie": f"hm_session={other}"}).status_code == 200   # valable avant
    login(client)                                          # la session de cette page
    bad = client.put("/api/me/password", json={"current": "faux mot de passe", "new": "un tout nouveau secret"}, headers=H)
    assert bad.status_code == 403
    same = client.put("/api/me/password", json={"current": PW, "new": PW}, headers=H)
    assert same.status_code == 400
    short = client.put("/api/me/password", json={"current": PW, "new": "court"}, headers=H)
    assert short.status_code == 422
    ok = client.put("/api/me/password", json={"current": PW, "new": "un tout nouveau secret"}, headers=H)
    assert ok.status_code == 200
    assert client.get("/api/me").status_code == 200                                    # cette page reste connectée
    assert client.get("/api/me", headers={"cookie": f"hm_session={other}"}).status_code == 401     # l'autre appareil non
    assert client.post("/api/auth/login", json={"email": "robin@test.local", "password": PW}).status_code == 401
    assert client.post("/api/auth/login", json={"email": "robin@test.local", "password": "un tout nouveau secret"}).status_code == 200
    assert sent and "a changé" in sent[-1][1]                                          # prévenu par e-mail


def test_forgot_password_link_is_single_use_and_reveals_nothing(client, monkeypatch):  # noqa: F811
    from app import db as dbm
    from app.models import PasswordReset
    sent = _mails(monkeypatch)
    other = _other_session(client)
    assert client.get("/api/me", headers={"cookie": f"hm_session={other}"}).status_code == 200   # valable avant
    unknown = client.post("/api/auth/password/forgot", json={"email": "personne@test.local"}, headers=H)
    known = client.post("/api/auth/password/forgot", json={"email": " Robin@Test.local "}, headers=H)
    assert unknown.status_code == known.status_code == 202 and unknown.json() == known.json()   # rien ne trahit un compte
    assert len(sent) == 1 and sent[0][0] == "robin@test.local"
    token = re.search(r"/login#/reset/([\w-]+)", sent[0][2]).group(1)
    s = next(dbm.get_db())
    assert s.query(PasswordReset).count() == 1 and token not in s.query(PasswordReset).one().token_hash   # empreinte seule
    s.close()
    assert client.post("/api/auth/password/reset", json={"token": "x" * 40, "password": "nouveau secret 2"}, headers=H).status_code == 404
    r = client.post("/api/auth/password/reset", json={"token": token, "password": "nouveau secret 2"}, headers=H)
    assert r.status_code == 200 and r.json() == {"go": "/app"}
    assert client.get("/api/me").status_code == 200                                    # connecté par le lien
    assert client.get("/api/me", headers={"cookie": f"hm_session={other}"}).status_code == 401     # toutes les autres sessions closes
    again = client.post("/api/auth/password/reset", json={"token": token, "password": "encore un autre"}, headers=H)
    assert again.status_code == 404                                                    # usage unique
    assert client.post("/api/auth/login", json={"email": "robin@test.local", "password": "nouveau secret 2"}).status_code == 200


def test_expired_link_and_new_request_replaces_the_old_one(client, monkeypatch):  # noqa: F811
    from datetime import timedelta

    from app import db as dbm
    from app.models import PasswordReset, now
    sent = _mails(monkeypatch)
    client.post("/api/auth/password/forgot", json={"email": "robin@test.local"}, headers=H)
    client.post("/api/auth/password/forgot", json={"email": "robin@test.local"}, headers=H)
    first, second = (re.search(r"/reset/([\w-]+)", m[2]).group(1) for m in sent)
    assert client.post("/api/auth/password/reset", json={"token": first, "password": "nouveau secret 3"}, headers=H).status_code == 404
    s = next(dbm.get_db())
    s.query(PasswordReset).update({"expires_at": now() - timedelta(minutes=1)})
    s.commit()
    s.close()
    assert client.post("/api/auth/password/reset", json={"token": second, "password": "nouveau secret 3"}, headers=H).status_code == 404


def test_account_without_password_creates_one_by_email(client, monkeypatch):  # noqa: F811
    from app import db as dbm
    from app.models import User
    _mails(monkeypatch)
    login(client)
    s = next(dbm.get_db())
    s.query(User).filter_by(email="robin@test.local").update({"password_hash": ""})
    s.commit()
    s.close()
    r = client.put("/api/me/password", json={"current": "", "new": "un tout nouveau secret"}, headers=H)
    assert r.status_code == 400 and "Mot de passe oublié" in r.json()["detail"]
