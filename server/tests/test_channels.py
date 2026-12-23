"""Autres notifications d'un aidant : e-mail, salon Discord, message privé Discord."""
import json
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.test_flow import H, client, login  # noqa: F401
from tests.test_push import pair

HOOK = "123456789012345678", "A" * 30 + "-_" + "b" * 36
URL = f"https://discord.com/api/webhooks/{HOOK[0]}/{HOOK[1]}"


@pytest.fixture()
def discord(monkeypatch):
    """Discord simulé : garde chaque appel ; `answers` fixe la réponse d'un chemin."""
    from app import channels
    box = {"calls": [], "answers": {}}

    class Reply:
        def __init__(self, code, data):
            self.status_code, self.data, self.content = code, data, json.dumps(data).encode()

        def json(self):
            return self.data

    class Fake:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return None

        async def request(self, method, url, **kw):
            assert url.startswith("https://discord.com/api/v10/")
            path = url.removeprefix("https://discord.com/api/v10")
            box["calls"].append((method, path, kw))
            queue = box["answers"].get((method, path))
            if isinstance(queue, list):
                return Reply(*(queue.pop(0) if len(queue) > 1 else queue[0]))
            return Reply(200, {"name": "Famille"})
    monkeypatch.setattr(channels, "http_client", Fake)
    return box


@pytest.fixture()
def mails(monkeypatch):
    from app import mailer
    box = []

    async def fake(to, subject, body):
        box.append((to, subject, body))
        return True
    monkeypatch.setattr(mailer, "send", fake)
    monkeypatch.setattr(mailer, "configured", lambda: True)
    return box


@pytest.fixture()
def app_ready(monkeypatch):
    from app.config import get_settings
    s = get_settings()
    monkeypatch.setattr(s, "discord_client_id", "42")
    monkeypatch.setattr(s, "discord_client_secret", "secret-de-l-application")
    monkeypatch.setattr(s, "discord_bot_token", "jeton-du-bot")
    return s


@pytest.fixture(autouse=True)
def fresh_limits():
    from app.security import limiter
    limiter.reset()


def flush(c):
    """Laisse partir les notifications confiées à la boucle du serveur."""
    from app import channels

    async def wait():
        import asyncio
        while channels._running:
            await asyncio.gather(*list(channels._running), return_exceptions=True)
    c.portal.call(wait)


def messages(box, kind="POST"):
    return [(p, kw["json"]) for m, p, kw in box["calls"] if m == kind and "json" in kw]


def say(c, agent, text="Bonjour, le code est 1234"):
    r = c.post("/api/agent/messages", json={"text": text}, headers={"Authorization": f"Bearer {agent['token']}"})
    assert r.status_code in (200, 201), r.text
    flush(c)


def warn(c, agent, title="Faux support"):
    r = c.post("/api/agent/alerts", headers={"Authorization": f"Bearer {agent['token']}"},
               json={"kind": "scam_page", "severity": "critical", "title": title, "detail": "détail privé", "tool": ""})
    assert r.status_code == 201, r.text
    flush(c)


# ------------------------------------------------------------------ e-mail
def test_email_goes_to_the_account_without_the_message(client, mails):  # noqa: F811
    login(client)
    assert client.get("/api/notifications").json()["channels"] == []
    c = client.post("/api/notifications/email", headers=H, json={"email": "autre@exemple.test"}).json()
    assert c["kind"] == "email" and c["only_away"] is True and c["events"] == ["help", "message", "alert"]
    assert client.post("/api/notifications/email", headers=H).json()["id"] == c["id"]       # une seule fois
    mails.clear()
    agent = pair(client)
    say(client, agent)
    me = client.get("/api/me").json()["email"]
    assert [m[0] for m in mails] == [me]
    assert "PC de Mamie" in mails[0][1] and "1234" not in mails[0][2] and "/app#/messages/" in mails[0][2]
    say(client, agent, "et encore")                      # d'affilée : pas de second e-mail
    assert len(mails) == 1


def test_email_waits_until_the_dashboard_is_out_of_sight(client, mails):  # noqa: F811
    login(client)
    client.post("/api/notifications/email", headers=H)
    agent = pair(client)
    from app.realtime import hub
    with client.websocket_connect("/ws/dashboard") as ws:
        ws.send_json({"type": "visible", "value": True})
        warn(client, agent)
        assert mails == []
        ws.send_json({"type": "visible", "value": False})        # onglet derrière un autre
        for _ in range(100):
            if not any(hub.is_watching(u) for u in list(hub.dashboards)):
                break
            client.get("/healthz")
        warn(client, agent)
        assert len(mails) == 1 and "détail privé" not in mails[0][2]


def test_only_chosen_events_are_sent(client, mails):  # noqa: F811
    login(client)
    c = client.post("/api/notifications/email", headers=H).json()
    agent = pair(client)
    r = client.patch(f"/api/notifications/{c['id']}", headers=H, json={"events": ["alert", "inconnu"], "only_away": False})
    assert r.json()["events"] == ["alert"] and r.json()["only_away"] is False
    assert client.patch(f"/api/notifications/{c['id']}", headers=H, json={"events": [], "only_away": False}).status_code == 422
    say(client, agent)
    assert mails == []
    warn(client, agent)
    assert len(mails) == 1


def test_email_needs_a_mail_service(client):  # noqa: F811
    login(client)
    assert client.get("/api/notifications").json()["email"] is False
    assert client.post("/api/notifications/email", headers=H).status_code == 409


@pytest.mark.parametrize("label,shown", [("www.arnaque.test", "www arnaque test"), ("https://arnaque.test/a", "https: arnaque test a"),
                                         ("PC salon/cuisine", "PC salon cuisine"), ("a@b.fr", "a b fr"), ("...", "...")])
def test_a_computer_name_is_never_a_link(label, shown):
    from app.channels import device_name
    from app.models import Device
    assert device_name(Device(label=label)) == shown


# ------------------------------------------------------------------ salon Discord par une adresse de webhook
@pytest.mark.parametrize("url", ["https://exemple.test/api/webhooks/123456789012345678/" + "a" * 68,
                                 "http://discord.com/api/webhooks/123456789012345678/" + "a" * 68,
                                 "https://discord.com.exemple.test/api/webhooks/123456789012345678/" + "a" * 68,
                                 "https://discord.com/api/webhooks/123456789012345678/../../users/@me", URL + "?wait=true", ""])
def test_only_discord_webhooks_are_accepted(client, discord, url):  # noqa: F811
    login(client)
    assert client.post("/api/notifications/discord", headers=H, json={"url": url}).status_code == 422
    assert discord["calls"] == []


def test_discord_channel_receives_our_name_and_no_private_text(client, discord):  # noqa: F811
    login(client)
    r = client.post("/api/notifications/discord", headers=H, json={"url": f" {URL} "})
    assert r.status_code == 201 and r.json()["label"] == "Famille" and r.json()["problem"] is None
    assert HOOK[1] not in r.text and HOOK[1] not in client.get("/api/notifications").text
    path, first = messages(discord)[0]
    assert path == f"/webhooks/{HOOK[0]}/{HOOK[1]}" and first["username"] == "Help Me." and "fonctionnent" in first["content"]
    agent = pair(client, "@everyone **PC**")
    say(client, agent)
    sent = messages(discord)[-1][1]
    assert sent["allowed_mentions"] == {"parse": []} and "1234" not in json.dumps(sent)
    assert "\\*\\*PC\\*\\*" in sent["content"] and "/app#/messages/" in sent["embeds"][0]["description"]


def test_webhook_secret_is_encrypted_in_the_database(client, discord):  # noqa: F811
    login(client)
    client.post("/api/notifications/discord", headers=H, json={"url": URL})
    from app import channels
    from app.db import session_scope
    from app.models import NotificationChannel
    with session_scope() as db:
        c = db.query(NotificationChannel).one()
        assert HOOK[1] not in c.secret and channels.unseal(c.secret, c.user_id) == HOOK[1]
        assert channels.unseal(c.secret, "quelqu-un-d-autre") is None
    assert HOOK[1] not in client.get("/api/me/export").content.decode("latin-1")


def test_unknown_webhook_is_refused(client, discord):  # noqa: F811
    login(client)
    discord["answers"][("GET", f"/webhooks/{HOOK[0]}/{HOOK[1]}")] = [(404, {})]
    assert client.post("/api/notifications/discord", headers=H, json={"url": URL}).status_code == 422
    assert client.get("/api/notifications").json()["channels"] == []


def test_a_webhook_that_disappeared_is_left_alone(client, discord):  # noqa: F811
    login(client)
    c = client.post("/api/notifications/discord", headers=H, json={"url": URL}).json()
    agent = pair(client)
    discord["answers"][("POST", f"/webhooks/{HOOK[0]}/{HOOK[1]}")] = [(404, {"code": 10015})]
    warn(client, agent)
    assert client.get("/api/notifications").json()["channels"][0]["problem"] == "gone"
    n = len(discord["calls"])
    warn(client, agent)
    assert len(discord["calls"]) == n                    # Discord demande de ne plus insister
    assert client.post(f"/api/notifications/{c['id']}/test", headers=H).status_code == 502
    discord["answers"].clear()
    assert client.post("/api/notifications/discord", headers=H, json={"url": URL}).json()["problem"] is None


def test_discord_asking_to_slow_down_is_obeyed_once(client, discord):  # noqa: F811
    login(client)
    client.post("/api/notifications/discord", headers=H, json={"url": URL})
    agent = pair(client)
    discord["calls"].clear()
    discord["answers"][("POST", f"/webhooks/{HOOK[0]}/{HOOK[1]}")] = [(429, {"retry_after": 0.01}), (204, {})]
    warn(client, agent)
    assert len(discord["calls"]) == 2
    assert client.get("/api/notifications").json()["channels"][0]["problem"] is None


# ------------------------------------------------------------------ choisir sur Discord
def start(c, to):
    r = c.get(f"/api/notifications/discord/start?to={to}", follow_redirects=False)
    assert r.status_code == 303, r.text
    u = urlsplit(r.headers["location"])
    assert f"{u.scheme}://{u.netloc}{u.path}" == "https://discord.com/oauth2/authorize"
    return {k: v[0] for k, v in parse_qs(u.query).items()}


def back(c, **params):
    r = c.get("/api/notifications/discord/callback", params=params, follow_redirects=False)
    assert r.status_code == 303
    return parse_qs(urlsplit(r.headers["location"]).query)["discord"][0]


def test_choosing_a_channel_on_discord(client, discord, app_ready):  # noqa: F811
    login(client)
    q = start(client, "channel")
    assert q["scope"] == "webhook.incoming" and q["redirect_uri"].endswith("/api/notifications/discord/callback")
    assert "secret-de-l-application" not in json.dumps(q)
    discord["answers"][("POST", "/oauth2/token")] = [(200, {"access_token": "x", "webhook": {"id": HOOK[0], "token": HOOK[1]}})]
    assert back(client, state="autre", code="c") == "failed" and discord["calls"] == []
    assert back(client, state=q["state"], code="c") == "failed"       # le cookie est parti avec l'essai précédent
    q = start(client, "channel")
    assert back(client, state=q["state"], code="c") == "ok"
    assert discord["calls"][0][2]["auth"] == ("42", "secret-de-l-application")
    c, = client.get("/api/notifications").json()["channels"]
    assert c["kind"] == "discord_channel"
    assert back(client, state=q["state"], code="c") == "failed"       # à usage unique
    # retiré ici : retiré aussi du salon, puisque Discord l'avait créé pour nous
    client.delete(f"/api/notifications/{c['id']}", headers=H)
    assert discord["calls"][-1][:2] == ("DELETE", f"/webhooks/{HOOK[0]}/{HOOK[1]}")


def test_a_pasted_webhook_stays_on_discord(client, discord):  # noqa: F811
    login(client)
    c = client.post("/api/notifications/discord", headers=H, json={"url": URL}).json()
    client.delete(f"/api/notifications/{c['id']}", headers=H)
    assert not [x for x in discord["calls"] if x[0] == "DELETE"]


def test_private_message(client, discord, app_ready):  # noqa: F811
    login(client)
    q = start(client, "dm")
    assert q["scope"] == "identify applications.commands" and q["integration_type"] == "1"
    discord["answers"] = {("POST", "/oauth2/token"): [(200, {"access_token": "acces"})],
                          ("GET", "/users/@me"): [(200, {"id": "77", "username": "robin", "global_name": "Rob"})],
                          ("POST", "/users/@me/channels"): [(200, {"id": "88"})]}
    assert back(client, state=q["state"], code="c") == "ok"
    c, = client.get("/api/notifications").json()["channels"]
    assert (c["kind"], c["label"]) == ("discord_dm", "Rob")
    path, _ = messages(discord)[-1]
    assert path == "/channels/88/messages" and discord["calls"][-1][2]["headers"] == {"Authorization": "Bot jeton-du-bot"}


@pytest.mark.parametrize("where", [("POST", "/users/@me/channels"), ("POST", "/channels/88/messages")])
def test_private_message_refused_by_discord(client, discord, app_ready, where):  # noqa: F811
    login(client)
    q = start(client, "dm")
    discord["answers"] = {("POST", "/oauth2/token"): [(200, {"access_token": "acces"})],
                          ("GET", "/users/@me"): [(200, {"id": "77", "username": "robin"})],
                          ("POST", "/users/@me/channels"): [(200, {"id": "88"})], where: [(403, {"code": 50278})]}
    assert back(client, state=q["state"], code="c") == "refused"
    assert client.get("/api/notifications").json()["channels"] == []


def test_discord_is_not_offered_without_an_application(client):  # noqa: F811
    login(client)
    assert client.get("/api/notifications").json()["discord"] == {"connect": False, "dm": False}
    for to in ("channel", "dm"):
        assert client.get(f"/api/notifications/discord/start?to={to}", follow_redirects=False).status_code == 404


# ------------------------------------------------------------------ chacun chez soi
def test_channels_belong_to_one_person(client, discord):  # noqa: F811
    login(client)
    c = client.post("/api/notifications/discord", headers=H, json={"url": URL}).json()
    client.post("/api/auth/logout", headers=H)
    assert client.get("/api/notifications").status_code == 401
    login(client, "other@test.local", "another password!")
    assert client.get("/api/notifications").json()["channels"] == []
    assert client.patch(f"/api/notifications/{c['id']}", headers=H, json={"events": ["help"], "only_away": False}).status_code == 404
    assert client.post(f"/api/notifications/{c['id']}/test", headers=H).status_code == 404
    assert client.delete(f"/api/notifications/{c['id']}", headers=H).status_code == 404


def test_deleting_the_account_removes_the_webhook(client, discord, app_ready):  # noqa: F811
    login(client)
    q = start(client, "channel")
    discord["answers"][("POST", "/oauth2/token")] = [(200, {"webhook": {"id": HOOK[0], "token": HOOK[1]}})]
    assert back(client, state=q["state"], code="c") == "ok"
    assert client.request("DELETE", "/api/me", headers=H, json={"password": "correct horse battery"}).status_code == 200
    assert discord["calls"][-1][:2] == ("DELETE", f"/webhooks/{HOOK[0]}/{HOOK[1]}")
    from app.db import session_scope
    from app.models import NotificationChannel
    with session_scope() as db:
        assert db.query(NotificationChannel).count() == 0


def test_every_channel_speaks_every_language():
    from app import channels, push
    from app.i18n import SUPPORTED
    assert set(channels.ACTION) == set(SUPPORTED)
    for lang in SUPPORTED:
        assert set(channels.ACTION[lang]) == set(channels.EVENTS)
        for kind in (*channels.EVENTS, "test"):
            m = channels.discord_message(kind, "PC", "https://exemple.test/app", lang)
            assert "{" not in m["content"] and m["embeds"][0]["description"]
            assert push.TEXTS[lang][kind]
