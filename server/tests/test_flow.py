import json

import pytest
from fastapi.testclient import TestClient

PNG_1PX = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")
H = {"x-helpme": "1"}
MODELS = {"model_first": "claude-haiku-5-5", "model_complex": "claude-sonnet-5-6",
          "model_expert": "claude-opus-5-6"}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("HELPME_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HELPME_SNAPSHOT_MIN_INTERVAL_S", "30")
    from app import config, db
    from app.security import limiter
    config.get_settings.cache_clear()
    db.reset_for_tests()
    limiter.reset()
    from app.main import app
    from app.models import User
    from app.security import hash_password
    with TestClient(app) as c:
        s = next(db.get_db())
        s.add(User(email="robin@test.local", name="Robin", password_hash=hash_password("correct horse battery")))
        s.add(User(email="other@test.local", name="Other", password_hash=hash_password("another password!")))
        s.commit()
        s.close()
        yield c
    db.reset_for_tests()


def login(c, email="robin@test.local", pw="correct horse battery"):
    r = c.post("/api/auth/login", json={"email": email, "password": pw})
    assert r.status_code == 200, r.text
    return r


def enroll(c, label="PC de Mamie"):
    code = c.post("/api/enrollments", json={"label": label}, headers=H).json()["code"]
    r = c.post("/api/agent/enroll", json={"code": code.lower().replace("-", " "), "hostname": "MAMIE-PC",
                                          "os": "Windows 11", "agent_version": "0.1.0"})
    assert r.status_code == 200, r.text
    return code, r.json()


def test_login_required_and_bad_password(client):
    assert client.get("/api/devices").status_code == 401
    r = client.post("/api/auth/login", json={"email": "robin@test.local", "password": "nope"})
    assert r.status_code == 401
    login(client)
    assert client.get("/api/me").json()["name"] == "Robin"


def test_csrf_header_required(client):
    login(client)
    assert client.post("/api/enrollments", json={"label": "x"}).status_code == 403


def test_enroll_snapshot_and_isolation(client):
    login(client)
    code, dev = enroll(client)
    assert dev["label"] == "PC de Mamie" and dev["helper_name"] == "Robin"
    auth = {"authorization": f"Bearer {dev['token']}"}

    # le code est à usage unique
    assert client.post("/api/agent/enroll", json={"code": code}).status_code == 400

    assert client.get("/api/agent/me", headers=auth).json()["device_id"] == dev["device_id"]
    meta = {"trigger": "button", "active_window": "Courrier - Outlook", "system": {"hostname": "MAMIE-PC", "os": "Windows 11"},
            "memory": {"total": 8, "used": 4}}
    r = client.post("/api/agent/snapshots", headers=auth, data={"meta": json.dumps(meta)},
                    files={"screenshot": ("s.png", PNG_1PX, "image/png")})
    assert r.status_code == 201, r.text
    sid = r.json()["id"]

    # limitation : une capture toutes les 30 s
    r2 = client.post("/api/agent/snapshots", headers=auth, data={"meta": json.dumps(meta)})
    assert r2.status_code == 429

    devices = client.get("/api/devices").json()
    assert devices[0]["unseen"] == 1 and devices[0]["last_snapshot"]["id"] == sid
    detail = client.get(f"/api/snapshots/{sid}").json()
    assert detail["active_window"] == "Courrier - Outlook" and detail["data"]["memory"]["total"] == 8
    img = client.get(f"/api/snapshots/{sid}/screenshot")
    assert img.status_code == 200 and img.content == PNG_1PX

    # un autre compte ne voit rien
    client.post("/api/auth/logout", headers=H)
    login(client, "other@test.local", "another password!")
    assert client.get("/api/devices").json() == []
    assert client.get(f"/api/snapshots/{sid}").status_code == 404
    assert client.get(f"/api/snapshots/{sid}/screenshot").status_code == 404


def test_rejects_non_image_upload(client):
    login(client)
    _, dev = enroll(client)
    r = client.post("/api/agent/snapshots", headers={"authorization": f"Bearer {dev['token']}"},
                    data={"meta": "{}"}, files={"screenshot": ("x.png", b"<script>", "image/png")})
    assert r.status_code == 415


def test_revoked_device_is_locked_out(client):
    login(client)
    _, dev = enroll(client)
    auth = {"authorization": f"Bearer {dev['token']}"}
    assert client.delete(f"/api/devices/{dev['device_id']}", headers=H).status_code == 200
    assert client.get("/api/agent/me", headers=auth).status_code == 401


def test_agent_presence_over_websocket(client):
    login(client)
    _, dev = enroll(client)
    with client.websocket_connect("/ws/dashboard") as dash:
        with client.websocket_connect("/ws/agent", headers={"authorization": f"Bearer {dev['token']}"}) as ag:
            msg = dash.receive_json()
            assert msg["type"] == "device.update" and msg["device"]["online"] is True
            ag.send_json({"type": "ping"})
            assert ag.receive_json() == {"type": "pong"}
        msg = dash.receive_json()
        assert msg["device"]["online"] is False


def test_agent_ws_rejects_bad_token(client):
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/agent", headers={"authorization": "Bearer hmd_nope"}) as ws:
            ws.receive_json()


def test_installer_download_carries_enrollment_code(client):
    from app.config import get_settings

    login(client)
    assert client.get("/api/installer").json() == {"available": False}
    assert client.post("/api/installer", json={"label": "PC de Papy"}, headers=H).status_code == 404

    rel = get_settings().releases_dir
    rel.mkdir(parents=True, exist_ok=True)
    (rel / "helpme-setup.exe").write_bytes(b"MZ fake installer")
    (rel / "latest.json").write_text('{"version": "0.2.0"}')
    st = client.get("/api/installer").json()
    assert st["available"] and st["version"] == "0.2.0"

    assert client.post("/api/installer", json={"label": "PC de Papy"}).status_code == 403   # anti-CSRF
    r = client.post("/api/installer", json={"label": "PC de Papy"}, headers=H)
    assert r.status_code == 200 and r.content == b"MZ fake installer"
    code = r.headers["x-enrollment-code"]
    assert f'HelpMe-Installer-{code}.exe' in r.headers["content-disposition"]

    # le code du nom de fichier appaire bien l'appareil, une seule fois
    ok = client.post("/api/agent/enroll", json={"code": code, "hostname": "PAPY-PC", "os": "Windows 11", "agent_version": "0.1.0"})
    assert ok.status_code == 200 and ok.json()["label"] == "PC de Papy"
    again = client.post("/api/agent/enroll", json={"code": code, "hostname": "X", "os": "Y", "agent_version": "0.1.0"})
    assert again.status_code == 400


def test_remote_control_requires_consent_and_stays_private(client):
    from app.main import app
    from app.models import ControlSession
    from app import db

    login(client)
    _, dev = enroll(client)
    agent_h = {"authorization": f"Bearer {dev['token']}"}
    with client.websocket_connect("/ws/dashboard") as dash, \
            client.websocket_connect("/ws/agent", headers=agent_h) as ag:
        assert dash.receive_json()["type"] == "device.update"            # appareil en ligne

        dash.send_json({"type": "control.request", "device_id": dev["device_id"]})
        req = ag.receive_json()
        assert req["type"] == "control.request" and req["helper_name"] == "Robin" and req["ice_servers"]
        sid = req["session"]
        assert dash.receive_json() == {"type": "control.pending", "session": sid, "device_id": dev["device_id"]}

        # pas de relais avant l'accord de la personne aidée
        dash.send_json({"type": "control.signal", "session": sid, "data": {"sdp": "x"}})
        # un deuxième contrôle simultané est refusé
        dash.send_json({"type": "control.request", "device_id": dev["device_id"]})
        assert dash.receive_json()["reason"] == "busy"

        # un autre compte ne peut pas s'immiscer dans la session
        with TestClient(app) as other:
            login(other, "other@test.local", "another password!")
            with other.websocket_connect("/ws/dashboard") as intruder:
                intruder.send_json({"type": "control.signal", "session": sid, "data": {"sdp": "evil"}})
                intruder.send_json({"type": "control.end", "session": sid})

        ag.send_json({"type": "control.answer", "session": sid, "accepted": True})
        ans = dash.receive_json()
        assert ans["type"] == "control.answer" and ans["accepted"] is True

        ag.send_json({"type": "control.signal", "session": sid, "data": {"type": "offer", "sdp": "v=0"}})
        assert dash.receive_json()["data"] == {"type": "offer", "sdp": "v=0"}
        dash.send_json({"type": "control.signal", "session": sid, "data": {"type": "answer", "sdp": "v=0"}})
        got = ag.receive_json()
        assert got["type"] == "control.signal" and got["data"]["type"] == "answer"   # pas le "x" d'avant l'accord ni l'intrus

        ag.send_json({"type": "control.end", "session": sid, "reason": "helped"})
        end = dash.receive_json()
        assert end["type"] == "control.ended" and end["reason"] == "helped"

    s = next(db.get_db())
    row = s.get(ControlSession, sid)
    assert row.accepted_at is not None and row.ended_at is not None and row.end_reason == "helped"
    s.close()


def test_remote_control_declined(client):
    login(client)
    _, dev = enroll(client)
    with client.websocket_connect("/ws/dashboard") as dash, \
            client.websocket_connect("/ws/agent", headers={"authorization": f"Bearer {dev['token']}"}) as ag:
        dash.receive_json()
        dash.send_json({"type": "control.request", "device_id": dev["device_id"]})
        sid = ag.receive_json()["session"]
        dash.receive_json()
        ag.send_json({"type": "control.answer", "session": sid, "accepted": False})
        assert dash.receive_json() == {"type": "control.ended", "session": sid, "device_id": dev["device_id"],
                                       "reason": "declined"}


def test_agent_update_offers_only_newer_signed_release(client):
    from app.config import get_settings

    login(client)
    _, agent = enroll(client)
    auth = {"authorization": f"Bearer {agent['token']}"}
    assert client.get("/api/agent/update?version=0.1.0").status_code == 401
    assert client.get("/api/agent/update?version=0.1.0", headers=auth).status_code == 204   # rien de publié

    rel = get_settings().releases_dir
    rel.mkdir(parents=True, exist_ok=True)
    (rel / "helpme-setup.exe").write_bytes(b"MZ new version")
    (rel / "latest.json").write_text('{"version": "0.1.10"}')
    assert client.get("/api/agent/update?version=0.1.0", headers=auth).status_code == 204   # non signée : jamais proposée

    (rel / "latest.json").write_text('{"version": "0.1.10", "signature": "c2ln"}')
    r = client.get("/api/agent/update?version=0.1.9", headers=auth)
    assert r.status_code == 200 and r.json() == {"version": "0.1.10", "signature": "c2ln", "size": 14}
    assert client.get("/api/agent/update?version=0.1.10", headers=auth).status_code == 204
    assert client.get("/api/agent/update?version=0.2.0", headers=auth).status_code == 204   # pas de retour arrière
    d = client.get("/api/agent/update/download", headers=auth)
    assert d.status_code == 200 and d.content == b"MZ new version"
    assert client.get("/api/agent/update/download").status_code == 401
    # la version installée remonte dans le dashboard
    assert client.get("/api/devices").json()[0]["agent_version"] == "0.2.0"


def test_elevation_service_requires_an_accepted_session(client):
    from app.control import Live, control

    login(client)
    _, mamie = enroll(client, "PC de Mamie")
    _, papy = enroll(client, "PC de Papy")
    auth = {"authorization": f"Bearer {mamie['token']}"}
    assert client.get("/api/agent/control/abc", headers=auth).status_code == 404
    s = Live(id="s1", user_id="u", device_id=mamie["device_id"], dashboard=None)
    control.sessions[s.id] = s
    try:
        assert client.get("/api/agent/control/s1", headers=auth).status_code == 404          # pas encore acceptée
        s.state = "active"
        assert client.get("/api/agent/control/s1", headers=auth).status_code == 200
        assert client.get("/api/agent/control/s1").status_code == 401                        # sans identifiant
        other = {"authorization": f"Bearer {papy['token']}"}
        assert client.get("/api/agent/control/s1", headers=other).status_code == 404         # autre appareil
    finally:
        control.sessions.pop(s.id, None)


OGG = b"OggS" + b"\0" * 60


def test_messages_both_ways_private_and_read_state(client):
    login(client)
    _, mamie = enroll(client, "PC de Mamie")
    dev = {"authorization": f"Bearer {mamie['token']}"}
    did = mamie["device_id"]

    # aidant → aidé (texte), aidé → aidant (texte + message vocal)
    r = client.post(f"/api/devices/{did}/messages", json={"text": "Bonjour Mamie !"}, headers=H)
    assert r.status_code == 201 and r.json()["sender"] == "helper"
    assert client.post(f"/api/devices/{did}/messages", json={"text": "x"}).status_code == 403          # anti-CSRF
    assert client.post("/api/agent/messages", json={"text": "Coucou"}, headers=dev).status_code == 201
    v = client.post("/api/agent/messages/media", data={"kind": "audio", "duration_s": "4.2"},
                    files={"file": ("voix.ogg", OGG, "audio/ogg")}, headers=dev)
    assert v.status_code == 201 and v.json()["kind"] == "audio" and v.json()["duration_s"] == 4.2
    bad = client.post("/api/agent/messages/media", data={"kind": "audio"},
                      files={"file": ("x.exe", b"MZ\x90\x00", "audio/ogg")}, headers=dev)
    assert bad.status_code == 415                                                              # format vérifié

    msgs = client.get(f"/api/devices/{did}/messages").json()
    assert [m["sender"] for m in msgs] == ["helper", "device", "device"]
    assert client.get("/api/devices").json()[0]["unread_messages"] == 2
    f = client.get(f"/api/messages/{v.json()['id']}/file")
    assert f.status_code == 200 and f.content == OGG
    assert client.get(f"/api/agent/messages/{v.json()['id']}/file", headers=dev).content == OGG

    client.post(f"/api/devices/{did}/messages/read", headers=H)
    assert client.get("/api/devices").json()[0]["unread_messages"] == 0
    assert client.get("/api/agent/messages", headers=dev).json()[0]["read"] is False         # pas encore lu par l'aidé
    client.post("/api/agent/messages/read", headers=dev)
    assert client.get("/api/agent/messages", headers=dev).json()[0]["read"] is True

    # un autre aidant ne voit rien
    client.post("/api/auth/logout", headers=H)
    login(client, "other@test.local", "another password!")
    assert client.get(f"/api/devices/{did}/messages").status_code == 404
    assert client.get(f"/api/messages/{v.json()['id']}/file").status_code == 404


def test_scam_alerts_reach_helper_and_allowed_tools_stay_quiet(client):
    login(client)
    _, dev = enroll(client)
    auth = {"authorization": f"Bearer {dev['token']}"}
    did = dev["device_id"]
    assert client.post("/api/agent/alerts", json={"kind": "rm -rf"}, headers=auth).status_code == 422
    r = client.post("/api/agent/alerts", headers=auth, json={
        "kind": "remote_tool", "severity": "critical", "title": "AnyDesk vient de s'ouvrir", "tool": "AnyDesk.exe"})
    assert r.status_code == 201 and r.json()["suppress"] is False
    assert client.get("/api/devices").json()[0]["alerts_unseen"] == 1

    # l'aidant indique qu'il utilise lui-même cet outil : plus d'alarme chez l'aidé
    client.post(f"/api/alerts/{r.json()['id']}/seen", json={"allow_tool": True}, headers=H)
    assert client.get(f"/api/devices/{did}/alerts").json()["allowed_tools"] == ["anydesk.exe"]
    again = client.post("/api/agent/alerts", headers=auth, json={"kind": "remote_tool", "tool": "AnyDesk.exe"})
    assert again.json()["suppress"] is True
    assert client.get("/api/devices").json()[0]["alerts_unseen"] == 0

    client.post("/api/auth/logout", headers=H)
    login(client, "other@test.local", "another password!")
    assert client.get(f"/api/devices/{did}/alerts").status_code == 404


def test_repair_actions_are_a_closed_catalog(client):
    login(client)
    _, dev = enroll(client)
    auth = {"authorization": f"Bearer {dev['token']}"}
    did = dev["device_id"]
    # appareil hors ligne : refusé
    assert client.post(f"/api/devices/{did}/actions", json={"kind": "flush_dns"}, headers=H).status_code == 409
    with client.websocket_connect("/ws/agent", headers=auth) as ag:
        for bad in ({"kind": "shell", "params": {"cmd": "format c:"}}, {"kind": "close_app", "params": {"app": "svchost.exe"}},
                    {"kind": "close_app", "params": {"app": "..\\evil"}}):
            assert client.post(f"/api/devices/{did}/actions", json=bad, headers=H).status_code == 422
        r = client.post(f"/api/devices/{did}/actions", json={"kind": "close_app", "params": {"app": "WINWORD.EXE"}}, headers=H)
        assert r.status_code == 201, r.text
        msg = ag.receive_json()
        while msg["type"] != "action.run":
            msg = ag.receive_json()
        assert msg["action"]["params"] == {"app": "WINWORD.EXE"} and "WINWORD.EXE" in msg["action"]["notice"]
        aid = r.json()["id"]
        # le service administrateur peut vérifier qu'une réparation est bien en cours
        assert client.get(f"/api/agent/actions/{aid}", headers=auth).json()["kind"] == "close_app"
        # l'agent renvoie une phrase-modèle et ses valeurs : chaque aidant la lit dans sa langue
        done = client.post(f"/api/agent/actions/{aid}/result", headers=auth, json={
            "ok": True, "message": "WINWORD.EXE fermé (2 processus)",
            "template": "{app} fermé ({n} processus)", "vars": {"app": "WINWORD.EXE", "n": 2}})
        assert done.json()["state"] == "done"
        assert client.get(f"/api/agent/actions/{aid}", headers=auth).status_code == 404
        last = client.get(f"/api/devices/{did}/actions").json()[0]
        assert last["result"] == "{app} fermé ({n} processus)"
        assert last["result_vars"] == {"app": "WINWORD.EXE", "n": 2}


def test_ai_diagnosis_keeps_only_safe_catalog_actions(client, monkeypatch):
    import time
    from types import SimpleNamespace
    from app import config, diagnosis
    monkeypatch.setenv("HELPME_DIAGNOSIS_ENABLED", "1")
    config.get_settings.cache_clear()
    seen = {}

    class FakeMessages:
        async def create(self, **kw):
            seen.update(kw)
            out = {"summary": "Word ne répond plus.", "cause": "WINWORD.EXE bloqué.", "urgency": "low",
                   "scam_suspected": False, "steps": ["Fermer Word", "Rouvrir le document"],
                   "actions": [{"kind": "close_app", "app": "WINWORD.EXE"}, {"kind": "close_app", "app": "svchost.exe"},
                               {"kind": "close_app", "app": "absent.exe"}, {"kind": "flush_dns", "app": ""}]}
            return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=json.dumps(out))],
                                   model=kw["model"],
                                   usage=SimpleNamespace(input_tokens=3000, output_tokens=1000,
                                                         cache_read_input_tokens=0, cache_creation_input_tokens=0))

    monkeypatch.setattr(diagnosis, "_client", SimpleNamespace(beta=SimpleNamespace(messages=FakeMessages())))
    login(client)
    _, dev = enroll(client)
    auth = {"authorization": f"Bearer {dev['token']}"}
    meta = {"trigger": "button", "active_window": "Document1 - Word (Ne répond pas)",
            "processes": [{"name": "WINWORD.EXE", "cpu_pct": 98}, {"name": "svchost.exe", "cpu_pct": 1}]}
    sid = client.post("/api/agent/snapshots", headers=auth, data={"meta": json.dumps(meta)},
                      files={"screenshot": ("s.png", PNG_1PX, "image/png")}).json()["id"]
    assert client.get(f"/api/snapshots/{sid}/diagnosis").json() == {"enabled": True, "diagnosis": None}   # pas automatique
    assert client.post(f"/api/snapshots/{sid}/diagnosis", headers=H).status_code == 202                  # à la demande
    for _ in range(50):
        d = client.get(f"/api/snapshots/{sid}/diagnosis").json()["diagnosis"]
        if d and d["state"] != "pending":
            break
        time.sleep(0.05)
    assert d["state"] == "done" and d["cause"] == "WINWORD.EXE bloqué."
    assert [(a["kind"], a.get("app")) for a in d["actions"]] == [("close_app", "WINWORD.EXE"), ("flush_dns", None)]
    assert seen["model"] == "claude-haiku-5-5" and "fallbacks" not in seen        # Haiku : pas de repli côté API
    assert seen["messages"][0]["content"][0]["type"] == "image"
    # coût réel enregistré : 3000 × 0,10 $ + 1000 × 0,50 $ par million de tokens = 0,0008 $
    from app import db as dbm
    from app.models import AIUsage
    s = next(dbm.get_db())
    u = s.query(AIUsage).one()
    assert u.device_id == dev["device_id"] and abs(u.cost_usd - 0.0008) < 1e-9
    s.close()


def test_admin_settings_are_admin_only_and_validated(client, monkeypatch):
    from app import config
    monkeypatch.setenv("HELPME_ADMIN_EMAILS", "robin@test.local")
    config.get_settings.cache_clear()
    login(client)
    assert client.get("/api/me").json()["admin"] is True
    cfg = client.get("/api/admin/settings").json()["diagnosis"]
    assert cfg["enabled"] is False and cfg["provider"] == "claude"
    good = {"enabled": True, "provider": "local", **MODELS,
            "local_url": "http://10.0.0.5:11434/", "local_model": "qwen2.5vl:7b"}
    for bad in ({**good, "provider": "openai"}, {**good, "local_url": "file:///etc/passwd"},
                {**good, "local_model": "x; rm -rf /"}):
        assert client.put("/api/admin/settings/diagnosis", json=bad, headers=H).status_code == 422
    saved = client.put("/api/admin/settings/diagnosis", json=good, headers=H).json()
    assert saved["local_url"] == "http://10.0.0.5:11434" and saved["enabled"] is True
    assert client.get("/api/admin/settings").json()["diagnosis"]["provider"] == "local"

    client.post("/api/auth/logout", headers=H)
    login(client, "other@test.local", "another password!")
    assert client.get("/api/me").json()["admin"] is False
    assert client.get("/api/admin/settings").status_code == 403
    assert client.put("/api/admin/settings/diagnosis", json=good, headers=H).status_code == 403


def test_local_model_diagnosis_through_ollama(client, monkeypatch):
    import time
    import httpx
    from app import config, diagnosis
    monkeypatch.setenv("HELPME_ADMIN_EMAILS", "robin@test.local")
    config.get_settings.cache_clear()
    calls = []

    def ollama(request: httpx.Request):
        body = json.loads(request.content)
        calls.append((str(request.url), body))
        out = {"summary": "Le disque est plein.", "cause": "Plus que 200 Mo libres.", "urgency": "medium",
               "scam_suspected": False, "steps": ["Libérer de la place"], "actions": [{"kind": "clean_temp", "app": ""}]}
        return httpx.Response(200, json={"message": {"role": "assistant", "content": json.dumps(out)}})

    real = httpx.AsyncClient
    monkeypatch.setattr(diagnosis.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(ollama), **kw))
    login(client)
    client.put("/api/admin/settings/diagnosis", headers=H, json={
        "enabled": True, "provider": "local", **MODELS,
        "local_url": "http://gpu.local:11434", "local_model": "qwen2.5vl:7b"})
    _, dev = enroll(client)
    auth = {"authorization": f"Bearer {dev['token']}"}
    sid = client.post("/api/agent/snapshots", headers=auth, data={"meta": json.dumps({"trigger": "button"})},
                      files={"screenshot": ("s.png", PNG_1PX, "image/png")}).json()["id"]
    assert client.get(f"/api/snapshots/{sid}/diagnosis").json() == {"enabled": True, "diagnosis": None}   # pas automatique
    assert client.post(f"/api/snapshots/{sid}/diagnosis", headers=H).status_code == 202                  # à la demande
    for _ in range(50):
        d = client.get(f"/api/snapshots/{sid}/diagnosis").json()["diagnosis"]
        if d and d["state"] != "pending":
            break
        time.sleep(0.05)
    assert d["state"] == "done" and d["actions"][0]["kind"] == "clean_temp", d
    url, body = calls[0]
    assert url == "http://gpu.local:11434/api/chat" and body["model"] == "qwen2.5vl:7b"
    assert body["format"]["required"] and body["messages"][1]["images"]          # capture jointe, sortie contrainte


def test_share_a_device_with_another_helper(client, monkeypatch):
    import re

    from app import mailer
    mails = []

    async def fake_send(to, subject, body):
        mails.append({"to": to, "body": body})
        return True
    monkeypatch.setattr(mailer, "send", fake_send)
    login(client)
    _, dev = enroll(client)
    did = dev["device_id"]
    auth = {"authorization": f"Bearer {dev['token']}"}
    inv = client.post(f"/api/devices/{did}/invites", json={"note": "Pour Julie"}, headers=H).json()
    token = inv["url"].split("#/invite/")[1]
    assert client.get(f"/api/devices/{did}/members").json()["invites"][0]["note"] == "Pour Julie"
    client.post("/api/auth/logout", headers=H)

    # la personne invitée voit à quoi elle est invitée, sans être connectée
    info = client.get(f"/api/invites/{token}").json()
    assert info == {"device_label": "PC de Mamie", "inviter": "Robin", "expires_at": info["expires_at"]}
    assert client.get("/api/invites/nimportequoi").status_code == 404

    # elle crée son compte depuis le lien : l'adresse est d'abord confirmée par e-mail
    no_terms = {"name": "Julie", "email": "julie@test.local", "password": "julie password"}
    assert client.post(f"/api/invites/{token}/register", json=no_terms, headers=H).status_code == 422
    # adresse déjà inscrite : même réponse (pas d'indice), et un e-mail « vous avez déjà un compte » à son titulaire
    taken = {"name": "X", "email": "OTHER@test.local", "password": "a long password", "accept_terms": True}
    assert client.post(f"/api/invites/{token}/register", json=taken, headers=H).json() == {"sent": True}
    assert mails[-1]["to"] == "other@test.local" and "/verify/" not in mails[-1]["body"]
    r = client.post(f"/api/invites/{token}/register", headers=H,
                    json={"name": "Julie", "email": "julie@test.local", "password": "julie password", "locale": "en-GB",
                          "accept_terms": True})
    assert r.status_code == 202 and r.json() == {"sent": True}, r.text
    assert client.get("/api/me").status_code == 401                  # aucun compte, aucune session avant confirmation
    assert client.get(f"/api/invites/{token}").status_code == 200    # l'invitation n'est pas encore consommée
    link = re.search(r"/login#/verify/([\w-]+)", mails[-1]["body"]).group(1)
    v = client.post("/api/auth/verify", json={"token": link})
    assert v.json() == {"go": f"/login#/invite/{token}"}               # la page de connexion rejoint l'appareil
    assert client.post(f"/api/invites/{token}/accept", headers=H).status_code == 200
    assert client.get("/api/me").json()["terms_ok"] is True
    assert client.get("/api/me").json()["locale"] == "en"
    devs = client.get("/api/devices").json()
    assert [d["id"] for d in devs] == [did] and devs[0]["owner_name"] == "Robin" and devs[0]["helpers"] == 2

    # le lien est à usage unique
    assert client.get(f"/api/invites/{token}").status_code == 404

    # mêmes outils que le propriétaire : captures, messages (signés), sans pouvoir supprimer ni partager
    client.post("/api/agent/snapshots", headers=auth, data={"meta": json.dumps({"trigger": "button"})})
    assert len(client.get(f"/api/devices/{did}/snapshots").json()) == 1
    m = client.post(f"/api/devices/{did}/messages", json={"text": "Coucou Mamie"}, headers=H).json()
    assert m["author"] == "Julie"
    assert client.get("/api/agent/messages", headers=auth).json()[-1]["author"] == "Julie"
    assert client.delete(f"/api/devices/{did}", headers=H).status_code == 403
    assert client.patch(f"/api/devices/{did}", json={"label": "x"}, headers=H).status_code == 403
    assert client.post(f"/api/devices/{did}/invites", json={}, headers=H).status_code == 403
    julie = client.get("/api/me").json()["id"]
    client.post("/api/auth/logout", headers=H)

    # un tiers ne voit rien
    login(client, "other@test.local", "another password!")
    assert client.get("/api/devices").json() == []
    assert client.get(f"/api/devices/{did}/snapshots").status_code == 404
    client.post("/api/auth/logout", headers=H)

    # le propriétaire retire Julie : elle perd l'accès
    login(client)
    members = client.get(f"/api/devices/{did}/members").json()["members"]
    assert [(x["name"], x["role"]) for x in members] == [("Robin", "owner"), ("Julie", "helper")]
    assert client.delete(f"/api/devices/{did}/members/{julie}", headers=H).status_code == 200
    client.post("/api/auth/logout", headers=H)
    login(client, "julie@test.local", "julie password")
    assert client.get("/api/devices").json() == []


def test_existing_account_accepts_invite_and_can_leave(client):
    login(client)
    _, dev = enroll(client)
    did = dev["device_id"]
    token = client.post(f"/api/devices/{did}/invites", json={}, headers=H).json()["url"].split("#/invite/")[1]
    client.post("/api/auth/logout", headers=H)
    login(client, "other@test.local", "another password!")
    assert client.post(f"/api/invites/{token}/accept", headers=H).json()["device_id"] == did
    me = client.get("/api/me").json()["id"]
    assert client.delete(f"/api/devices/{did}/members/{me}", headers=H).status_code == 200   # se retirer
    assert client.get("/api/devices").json() == []


def test_add_missing_columns_migrates_old_tables(tmp_path, monkeypatch):
    import sqlite3
    db_file = tmp_path / "old.db"
    con = sqlite3.connect(db_file)
    con.execute("create table users (id varchar(32) primary key, email varchar(254), name varchar(80), "
                "password_hash varchar(255), created_at datetime)")
    con.commit()
    con.close()
    monkeypatch.setenv("HELPME_DATABASE_URL", f"sqlite:///{db_file.as_posix()}")
    from app import config, db
    config.get_settings.cache_clear()
    db.reset_for_tests()
    db.init_db()
    cols = {r[1] for r in sqlite3.connect(db_file).execute("pragma table_info(users)")}
    assert "locale" in cols
    db.reset_for_tests()
