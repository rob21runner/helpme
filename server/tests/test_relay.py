"""Relais de connexion d'une prise en main (relay.py) : Cloudflare simulé, coturn, pannes, et ce que voient l'agent,
l'aidant et la politique de confidentialité."""
import asyncio
import base64
import hashlib
import hmac
import json
import logging
import time

import httpx
import pytest

from app import relay
from app.config import get_settings
from test_flow import client, enroll, login  # noqa: F401

KEY, TOKEN = "cle-de-test", "jeton-secret-de-test"
ANSWER = {"iceServers": [
    {"urls": ["stun:stun.cloudflare.com:3478", "stun:stun.cloudflare.com:443"]},
    {"urls": ["turn:turn.cloudflare.com:3478?transport=udp", "turn:turn.cloudflare.com:3478?transport=tcp",
              "turns:turn.cloudflare.com:5349?transport=tcp", "turns:turn.cloudflare.com:443?transport=tcp"],
     "username": "u" * 40, "credential": "motdepasse"}]}


@pytest.fixture()
def cloudflare(client, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HELPME_TURN_CLOUDFLARE_KEY_ID", KEY)
    monkeypatch.setenv("HELPME_TURN_CLOUDFLARE_TOKEN", TOKEN)
    get_settings.cache_clear()
    calls = []

    def answer(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(204) if request.url.path.endswith("/revoke") else httpx.Response(201, json=ANSWER)

    monkeypatch.setattr(relay, "_transport", httpx.MockTransport(answer))
    return calls


def test_cloudflare_gives_a_short_list_with_a_temporary_login(cloudflare):
    servers = asyncio.run(relay.servers_for("s1"))
    assert relay.has_relay(servers)
    urls = [u for e in servers for u in e["urls"]]
    assert urls == ["stun:stun.cloudflare.com:3478", "turn:turn.cloudflare.com:3478?transport=udp",
                    "turns:turn.cloudflare.com:443?transport=tcp"]
    assert "google" not in json.dumps(servers)
    r = cloudflare[0]
    assert r.url.host == "rtc.live.cloudflare.com" and f"/keys/{KEY}/credentials/generate-ice-servers" in r.url.path
    assert r.headers["authorization"] == f"Bearer {TOKEN}"
    assert 60 <= json.loads(r.content)["ttl"] <= 172800
    assert TOKEN not in json.dumps(servers)


@pytest.mark.parametrize("failure", [httpx.Response(401), httpx.Response(200, text="<html>"), httpx.Response(200, json=[]),
                                     httpx.Response(201, json={"iceServers": []}), httpx.ConnectTimeout("lent")])
def test_a_cloudflare_outage_never_blocks_the_help(cloudflare, monkeypatch, caplog, failure):
    def answer(_request):
        if isinstance(failure, Exception):
            raise failure
        return failure

    monkeypatch.setattr(relay, "_transport", httpx.MockTransport(answer))
    with caplog.at_level(logging.INFO):
        servers = asyncio.run(relay.servers_for("s1"))
    assert servers == get_settings().ice_server_list and not relay.has_relay(servers)
    assert "relais Cloudflare" in caplog.text and TOKEN not in caplog.text


def test_coturn_login_is_signed_and_expires(client, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HELPME_TURN_URLS", "turn:relais.test:3478, turns:relais.test:5349")
    monkeypatch.setenv("HELPME_TURN_SECRET", "partage")
    get_settings.cache_clear()
    entry = asyncio.run(relay.servers_for("abc"))[-1]
    assert entry["urls"] == ["turn:relais.test:3478", "turns:relais.test:5349"]
    expires, session = entry["username"].split(":")
    assert session == "abc" and 5 * 3600 < int(expires) - time.time() <= 6 * 3600
    assert entry["credential"] == base64.b64encode(
        hmac.new(b"partage", entry["username"].encode(), hashlib.sha1).digest()).decode()


def test_session_uses_one_login_then_revokes_it(client, cloudflare, caplog):  # noqa: F811
    login(client)
    _, dev = enroll(client)
    with client.websocket_connect("/ws/dashboard") as dash, \
            client.websocket_connect("/ws/agent", headers={"authorization": f"Bearer {dev['token']}"}) as ag:
        assert dash.receive_json()["type"] == "device.update"
        dash.send_json({"type": "control.request", "device_id": dev["device_id"]})
        req = ag.receive_json()
        assert relay.has_relay(req["ice_servers"])
        assert dash.receive_json()["type"] == "control.pending"
        ag.send_json({"type": "control.answer", "session": req["session"], "accepted": True})
        assert dash.receive_json()["ice_servers"] == req["ice_servers"]
        with caplog.at_level(logging.WARNING):
            dash.send_json({"type": "control.end", "session": req["session"], "reason": "network",
                            "detail": "iPhone Safari, failed, host/srflx\n<b>é</b>"})
            end = ag.receive_json()
            assert (end["type"], end["session"], end["reason"]) == ("control.ended", req["session"], "network")
        for _ in range(100):
            if len(cloudflare) == 2:
                break
            time.sleep(0.02)
    assert cloudflare[1].url.path.endswith(f"/credentials/{'u' * 40}/revoke") and len(cloudflare) == 2
    line = next(r.getMessage() for r in caplog.records if "connexion impossible" in r.getMessage())
    assert "iPhone Safari, failed, host/srflx" in line and "relais : oui" in line and "\n" not in line and "<" not in line


def test_privacy_page_names_the_relay(client, cloudflare, monkeypatch):  # noqa: F811
    page = client.get("/legal/privacy").text
    assert "Cloudflare, Inc." in page and "serveur STUN" not in page
    monkeypatch.setenv("HELPME_TURN_CLOUDFLARE_KEY_ID", "")
    get_settings.cache_clear()
    page = client.get("/legal/privacy").text
    assert "Cloudflare, Inc." not in page and "serveur STUN" in page
