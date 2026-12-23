"""Relais de connexion : temps compté par aidant, limites, suspension, alertes à l'administrateur."""
import json
import time
from datetime import timedelta

import httpx
import pytest

from app import channels, control as control_module, push, relay, relay_usage
from app.config import get_settings
from app.control import control
from app.db import session_scope
from app.models import ControlSession, NotificationChannel, RelayUsage, User, now
from test_flow import H, client, enroll, login  # noqa: F401
from test_relay import cloudflare  # noqa: F401

ADMIN = "robin@test.local"


@pytest.fixture()
def clock(monkeypatch):
    """Horloge du serveur, avancée à la main ; les relevés automatiques ne tournent pas."""
    class Clock:
        t = 1000.0

        def __call__(self):
            return self.t

        def forward(self, seconds):
            self.t += seconds

    c = Clock()
    monkeypatch.setattr(control_module, "_clock", c)
    monkeypatch.setattr(control_module, "TICK_S", 3600)
    return c


@pytest.fixture()
def alerts(monkeypatch):
    sent = []
    monkeypatch.setattr(channels, "notify_admins", lambda db, kind, amount="": sent.append((kind, amount)))
    return sent


def settings(monkeypatch, **values):
    for k, v in values.items():
        monkeypatch.setenv(f"HELPME_{k.upper()}", str(v))
    get_settings.cache_clear()


def me():
    with session_scope() as db:
        return db.query(User).filter(User.email == ADMIN).one().id


def usage():
    with session_scope() as db:
        r = db.query(RelayUsage).one_or_none()
        return (r.sessions, r.seconds, r.bytes) if r else (0, 0, 0)


class Help:
    """Une prise en main acceptée, vue des deux côtés."""
    def __init__(self, client, dev):  # noqa: F811
        self.client, self.dev = client, dev

    def __enter__(self):
        self.d = self.client.websocket_connect("/ws/dashboard")
        self.a = self.client.websocket_connect("/ws/agent", headers={"authorization": f"Bearer {self.dev['token']}"})
        self.dash = self.d.__enter__()
        self.agent = self.a.__enter__()
        assert self.dash.receive_json()["type"] == "device.update"
        self.dash.send_json({"type": "control.request", "device_id": self.dev["device_id"]})
        self.request = self.agent.receive_json()
        self.id = self.request["session"]
        assert self.dash.receive_json()["type"] == "control.pending"
        self.agent.send_json({"type": "control.answer", "session": self.id, "accepted": True})
        self.answer = self.dash.receive_json()
        return self

    def path(self, relayed, size=0):
        self.dash.send_json({"type": "control.path", "session": self.id, "relay": relayed, "bytes": size})
        self.sync()

    def sync(self):
        """Le serveur traite les messages dans l'ordre : la réponse à celui-ci prouve que les précédents sont passés."""
        self.dash.send_json({"type": "control.signal", "session": self.id, "data": {"candidate": "x"}})
        assert self.agent.receive_json()["type"] == "control.signal"

    def check(self):
        self.d.portal.call(control._check, control.sessions[self.id])

    def __exit__(self, *exc):
        self.a.__exit__(*exc)
        self.d.__exit__(*exc)


def test_relayed_time_is_counted_by_the_server(client, cloudflare, clock):  # noqa: F811
    login(client)
    _, dev = enroll(client)
    with Help(client, dev) as s:
        assert s.answer["relay"] == "ok" and relay.has_relay(s.answer["ice_servers"])
        clock.forward(5)
        s.path(True, 1_000)
        clock.forward(20)
        s.path(True, 2_000_000)
        assert usage() == (1, 25, 2_001_000)
        clock.forward(20)
        s.path(False)                     # la connexion devient directe : la suite ne compte plus
        clock.forward(600)
        s.path(False, 999)
    assert usage() == (1, 45, 2_001_000)


def test_direct_help_is_never_counted_nor_stopped(client, cloudflare, clock, monkeypatch):  # noqa: F811
    settings(monkeypatch, relay_session_minutes=30)
    login(client)
    _, dev = enroll(client)
    with Help(client, dev) as s:
        clock.forward(3)
        s.path(False, 10**9)
        clock.forward(5 * 3600)
        s.check()
        s.sync()
        assert s.id in control.sessions
    assert usage() == (0, 0, 0)


@pytest.mark.parametrize("size", [-5, 10**15, "beaucoup", None, True])
def test_a_page_cannot_invent_a_volume(client, cloudflare, clock, size):  # noqa: F811
    login(client)
    _, dev = enroll(client)
    with Help(client, dev) as s:
        clock.forward(10)
        s.path(True, size)
    assert usage()[1] == 10 and 0 <= usage()[2] <= 10 * control_module.MAX_BYTES_S


def test_a_silent_page_is_counted_as_relayed(client, cloudflare, clock):  # noqa: F811
    login(client)
    _, dev = enroll(client)
    with Help(client, dev) as s:
        clock.forward(30)
        s.check()
        assert usage() == (0, 0, 0)       # la connexion s'établit peut-être encore
        clock.forward(60)
        s.check()
        assert usage() == (1, 90, 0)


def test_relayed_help_ends_at_the_limit_after_a_warning(client, cloudflare, clock, monkeypatch):  # noqa: F811
    settings(monkeypatch, relay_session_minutes=30)
    login(client)
    _, dev = enroll(client)
    with Help(client, dev) as s:
        assert s.answer["relay_minutes"] == 30
        ttl = json.loads(cloudflare[0].content)["ttl"]
        assert 30 * 60 < ttl <= 45 * 60   # un identifiant recopié ne sert pas longtemps
        s.path(True)
        clock.forward(26 * 60)
        s.check()
        warning = s.dash.receive_json()
        assert (warning["type"], warning["minutes"]) == ("control.relay", 4)
        s.check()                         # prévenu une seule fois
        clock.forward(5 * 60)
        s.check()
        assert s.dash.receive_json()["reason"] == "relay_limit"
        assert s.agent.receive_json()["reason"] == "relay_limit"
        assert s.id not in control.sessions


def test_month_used_up_leaves_direct_connections(client, cloudflare, clock, alerts, monkeypatch):  # noqa: F811
    settings(monkeypatch, relay_monthly_hours=1, relay_session_minutes=0)
    login(client)
    _, dev = enroll(client)
    with Help(client, dev) as s:
        s.path(True)
        clock.forward(49 * 60)
        s.path(True)
        assert alerts == [("relay_near", "")]
        clock.forward(12 * 60)
        s.path(True)
    assert alerts == [("relay_near", ""), ("relay_limit", "")]
    with Help(client, dev) as s:
        assert s.answer["relay"] == "month" and not relay.has_relay(s.answer["ice_servers"])
        assert s.answer["ice_servers"] == [{"urls": ["stun:stun.cloudflare.com:3478"]}] == s.request["ice_servers"]
        clock.forward(3600)
        s.path(True)                      # sans identifiant, rien n'a pu passer par le relais
    assert usage()[1] == 61 * 60
    with session_scope() as db:
        db.get(User, me()).relay_access = "always"
        db.commit()
    with Help(client, dev) as s:
        assert s.answer["relay"] == "ok" and s.answer["relay_minutes"] == 0
        s.path(True)
        clock.forward(600)
        s.path(True)
    assert len(alerts) == 2               # chaque alerte part une seule fois


def test_a_session_started_near_the_end_of_the_month_quota_is_shorter(client, cloudflare, monkeypatch):  # noqa: F811
    settings(monkeypatch, relay_monthly_hours=1, relay_session_minutes=60)
    login(client)
    uid = me()
    with session_scope() as db:
        user = db.get(User, uid)
        for used, expected in ((0, 3600), (1800, 1800), (3500, relay_usage.MIN_SESSION_S)):
            db.merge(RelayUsage(user_id=uid, month=relay_usage.this_month(), sessions=1, seconds=used, bytes=0))
            db.commit()
            assert relay_usage.session_limit_s(db, user) == expected


def test_total_volume_alerts_once(client, alerts, monkeypatch):  # noqa: F811
    settings(monkeypatch, relay_alert_gb=2, relay_monthly_hours=0)
    login(client)
    uid = me()
    with session_scope() as db:
        relay_usage.add(db, uid, 60, 1_900_000_000, True)
        assert alerts == []
        relay_usage.add(db, uid, 60, 200_000_000, False)
        relay_usage.add(db, uid, 60, 200_000_000, False)
    assert alerts == [("relay_total", "2")]


def test_admin_suspends_a_helper(client, cloudflare, clock, monkeypatch):  # noqa: F811
    settings(monkeypatch, admin_emails=ADMIN)
    login(client)
    _, dev = enroll(client)
    url = f"/api/admin/customers/{me()}/relay"
    with Help(client, dev) as s:
        s.path(True)
        clock.forward(120)
        r = client.put(url, json={"access": "blocked"}, headers=H)
        assert r.status_code == 200 and r.json()["relay"]["state"] == "blocked"
        assert s.dash.receive_json()["reason"] == "relay_blocked"
        assert s.agent.receive_json()["reason"] == "relay_blocked"
    with Help(client, dev) as s:
        assert s.answer["relay"] == "blocked" and not relay.has_relay(s.answer["ice_servers"])
    assert client.put(url, json={"access": "auto"}, headers=H).json()["relay"]["access"] == "auto"
    with Help(client, dev) as s:          # connexion directe : l'aide en cours continue, l'identifiant est retiré
        s.path(False)
        before = len(cloudflare)
        assert client.put(url, json={"access": "blocked"}, headers=H).status_code == 200
        s.sync()
        assert s.id in control.sessions
        for _ in range(100):
            if len(cloudflare) > before:
                break
            time.sleep(0.02)
        assert cloudflare[-1].url.path.endswith("/revoke")
    assert client.put(url, json={"access": "autre"}, headers=H).status_code == 422


def test_admin_sees_figures_and_sets_limits(client, cloudflare, monkeypatch):  # noqa: F811
    settings(monkeypatch, admin_emails=ADMIN)
    login(client)
    uid = me()
    with session_scope() as db:
        relay_usage.add(db, uid, 7200, 3_000_000_000, True)
    o = client.get("/api/admin/overview").json()["relay"]
    assert o["kind"] == "cloudflare" and o["total"] == {"users": 1, "sessions": 1, "seconds": 7200, "bytes": 3_000_000_000}
    assert o["top"][0]["id"] == uid and "@" not in o["top"][0]["name"]
    limits = {"session_minutes": 45, "monthly_hours": 2, "alert_gb": 500}
    assert client.get("/api/admin/settings").json()["relay"]["limits"] == {k: 0 for k in limits}   # auto-hébergement
    assert client.put("/api/admin/settings/relay-limits", json=limits, headers=H).json() == limits
    assert client.get("/api/admin/settings").json()["relay"]["limits"] == limits
    assert client.put("/api/admin/settings/relay-limits", json=limits | {"monthly_hours": -1}, headers=H).status_code == 422
    d = client.get(f"/api/admin/customers/{uid}").json()["relay"]
    assert d == {"access": "auto", "state": "month", "seconds": 7200, "bytes": 3_000_000_000, "sessions": 1, "monthly_hours": 2}
    terms = client.get("/legal/terms").text
    assert "45 minutes par prise en main et 2 heures par aidant et par mois" in terms


def test_admin_sees_direct_sessions_beside_relayed_ones(client, cloudflare, monkeypatch):  # noqa: F811
    """Tout est passé en direct : le relais reste à zéro, mais le total du mois montre que les prises en main ont eu lieu."""
    settings(monkeypatch, admin_emails=ADMIN)
    login(client)
    uid, (_, dev) = me(), enroll(client)
    with Help(client, dev) as s:
        s.path(False)
    o = client.get("/api/admin/overview").json()["relay"]
    assert (o["accepted"], o["total"]["sessions"], o["top"]) == (1, 0, [])
    with session_scope() as db:                    # le mois d'avant ne compte pas ; un ordinateur retiré non plus
        db.query(ControlSession).update({"accepted_at": now() - timedelta(days=32)})
        relay_usage.add(db, uid, 60, 0, True)
        relay_usage.add(db, uid, 60, 0, True)
    o = client.get("/api/admin/overview").json()["relay"]
    assert (o["accepted"], o["total"]["sessions"]) == (2, 2)


def test_relay_settings_are_for_the_admin_only(client, cloudflare):  # noqa: F811
    login(client)
    assert client.put(f"/api/admin/customers/{me()}/relay", json={"access": "always"}, headers=H).status_code == 403
    assert client.put("/api/admin/settings/relay-limits",
                      json={"session_minutes": 0, "monthly_hours": 0, "alert_gb": 0}, headers=H).status_code == 403


def test_old_months_are_forgotten_and_mine_are_exported(client):  # noqa: F811
    import io
    import zipfile

    from app import compliance
    login(client)
    uid = me()
    with session_scope() as db:
        for month in ("2020-01", relay_usage.oldest_month(), relay_usage.this_month()):
            db.add(RelayUsage(user_id=uid, month=month, sessions=1, seconds=60, bytes=5))
        db.commit()
        compliance.purge(db)
        assert {r.month for r in db.query(RelayUsage)} == {relay_usage.oldest_month(), relay_usage.this_month()}
        data = json.loads(zipfile.ZipFile(io.BytesIO(compliance.export_zip(db, db.get(User, uid)))).read("help-me-data.json"))
    assert data["connection_relay_by_month"][-1] == {"month": relay_usage.this_month(), "sessions": 1, "seconds": 60, "bytes": 5}


def test_admin_alert_reaches_email_and_discord_without_a_name(client, monkeypatch):  # noqa: F811
    import asyncio
    settings(monkeypatch, admin_emails=ADMIN)
    login(client)
    mails, posts = [], []

    async def fake_mail(kind, to, locale, name, **kw):
        mails.append((kind, to, kw))
        return True

    monkeypatch.setattr(channels.emails, "send", fake_mail)
    monkeypatch.setattr(channels.mailer, "configured", lambda: True)
    monkeypatch.setattr(channels, "http_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: posts.append(json.loads(r.content)) or httpx.Response(204))))

    async def run():
        with session_scope() as db:
            uid = me()
            for target, events in (("1" * 18, "help,message,alert"), ("2" * 18, "help")):
                db.add(NotificationChannel(user_id=uid, kind="discord_channel", target=target, events=events,
                                           secret=channels.seal("s" * 60, uid)))
            db.commit()
            channels.notify_admins(db, "relay_total", "800")
        await asyncio.gather(*channels._running)

    asyncio.run(run())
    assert [(k, to) for k, to, _ in mails] == [("notify_relay_total", ADMIN)] and mails[0][2]["link"].endswith("/app#/admin")
    assert len(posts) == 1 and "800 Go" in posts[0]["content"] and "Robin" not in json.dumps(posts)
    for lang in push.TEXTS:
        for kind in channels.ADMIN_EVENTS:
            assert channels.discord_message(kind, "800", "https://x", lang)["content"]
            assert channels.emails.compose(f"notify_{kind}", lang, device="800", link="https://x")[1]
