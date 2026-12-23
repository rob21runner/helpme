"""Pannes : rien de ce qui arrive à l'un (réseau coupé, base occupée, erreur imprévue) ne doit bloquer les autres."""
import asyncio
import json
import time

import pytest

from tests.test_flow import H, client, enroll, login  # noqa: F401


def test_unanswered_request_tells_both_sides(client, monkeypatch):
    """La minuterie d'expiration s'annulait elle-même avant d'avoir prévenu l'aidant et la personne aidée."""
    monkeypatch.setenv("HELPME_CONTROL_REQUEST_TIMEOUT_S", "1")
    from app.config import get_settings
    get_settings.cache_clear()
    from app.control import control
    from app.realtime import hub
    real = hub.to_agent

    async def slow_to_agent(device_id, message):       # réseau réel : l'envoi rend la main
        await asyncio.sleep(0.01)
        return await real(device_id, message)
    monkeypatch.setattr(hub, "to_agent", slow_to_agent)
    login(client)
    _, dev = enroll(client)
    with client.websocket_connect("/ws/dashboard") as dash, \
            client.websocket_connect("/ws/agent", headers={"authorization": f"Bearer {dev['token']}"}) as ag:
        dash.receive_json()
        dash.send_json({"type": "control.request", "device_id": dev["device_id"]})
        sid = ag.receive_json()["session"]
        assert dash.receive_json()["type"] == "control.pending"
        ag_end, dash_end = ag.receive_json(), dash.receive_json()
        assert ag_end["type"] == dash_end["type"] == "control.ended"
        assert ag_end["session"] == sid and dash_end["reason"] == "timeout"
    assert not control.sessions


def test_device_never_stays_online_after_a_failed_welcome(client, monkeypatch):
    from app.realtime import hub
    from app.routes import agent
    login(client)
    _, dev = enroll(client)

    def boom(*_a, **_k):
        raise RuntimeError("base occupée")
    monkeypatch.setattr(agent, "device_out", boom)
    with pytest.raises(Exception):
        with client.websocket_connect("/ws/agent", headers={"authorization": f"Bearer {dev['token']}"}) as ag:
            ag.receive_json()
    assert not hub.is_online(dev["device_id"])


def test_unreachable_dashboard_does_not_hold_the_others(monkeypatch):
    from app import realtime
    monkeypatch.setattr(realtime, "SEND_TIMEOUT_S", 0.2)
    got = []

    class Dead:
        async def send_json(self, _):
            await asyncio.sleep(60)

    class Alive:
        async def send_json(self, m):
            got.append(m)

    async def go():
        hub = realtime.Hub()
        hub.add_dashboard("u", Dead())
        hub.add_dashboard("u", Alive())
        t = time.monotonic()
        await hub.to_user("u", {"a": 1})
        assert time.monotonic() - t < 2 and got == [{"a": 1}]
        assert len(hub.dashboards["u"]) == 1            # le téléphone injoignable est oublié
    asyncio.run(go())


def test_rate_limiter_forgets_old_addresses(monkeypatch):
    from app import security
    clock = [1000.0]
    monkeypatch.setattr(security.time, "monotonic", lambda: clock[0])
    lim = security.RateLimiter()
    for i in range(500):
        lim.check(f"login:{i}", limit=1, window_s=60)
    lim.check("long", limit=1, window_s=3600)
    clock[0] += 400
    lim.check("x", limit=1, window_s=60)
    assert set(lim._hits) == {"long", "x"}
    with pytest.raises(security.HTTPException):         # un compteur encore valable compte toujours
        lim.check("long", limit=1, window_s=3600)


@pytest.mark.parametrize("meta", ['{"cpu": {"usage_pct": NaN}, "memory": {"total": Infinity}}', "[" * 100_000])
def test_odd_metadata_never_breaks_the_dashboard(client, meta):
    login(client)
    _, dev = enroll(client)
    r = client.post("/api/agent/snapshots", data={"meta": meta}, headers={"authorization": f"Bearer {dev['token']}"})
    assert r.status_code in (201, 422)
    assert client.get("/api/devices").status_code == 200
    if r.status_code == 201:
        assert client.get(f"/api/snapshots/{r.json()['id']}").status_code == 200


def test_analysis_never_stays_pending(client, monkeypatch):
    from app import db, diagnosis
    from app.models import Diagnosis
    login(client)
    _, dev = enroll(client)
    r = client.post("/api/agent/snapshots", data={"meta": json.dumps({"active_window": "x"})},
                    headers={"authorization": f"Bearer {dev['token']}"})
    sid = r.json()["id"]
    with db.session_scope() as s:
        s.add(Diagnosis(snapshot_id=sid, state="pending"))
        s.commit()

    async def boom(*_a, **_k):
        raise TypeError("imprévu")
    monkeypatch.setattr(diagnosis, "ask_claude", boom)
    monkeypatch.setattr(diagnosis, "ask_local", boom)
    asyncio.run(diagnosis.run(sid))
    with db.session_scope() as s:
        d = s.get(Diagnosis, sid)
        assert d.state == "failed" and d.error
        d.state = "pending"                              # serveur arrêté au milieu d'une analyse
        s.commit()
    diagnosis.fail_interrupted()
    with db.session_scope() as s:
        assert s.get(Diagnosis, sid).state == "failed"


def test_broken_notification_does_not_fail_the_help_request(client, monkeypatch):
    monkeypatch.setenv("HELPME_DISCORD_WEBHOOK", "http://[adresse invalide")
    from app.config import get_settings
    get_settings.cache_clear()
    login(client)
    _, dev = enroll(client)
    r = client.post("/api/agent/snapshots", data={"meta": "{}"}, headers={"authorization": f"Bearer {dev['token']}"})
    assert r.status_code == 201
