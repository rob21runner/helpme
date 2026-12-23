"""Notifications sur l'appareil (Web Push) et installeur tenu à part des mises à jour."""
import json
import time

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from tests.test_flow import H, client, login  # noqa: F401

FCM = "https://fcm.googleapis.com/fcm/send/abcdefghijklmnop"


def keypair():
    from app.push import _point, b64
    k = ec.generate_private_key(ec.SECP256R1())
    return k, b64(_point(k.public_key()))


def decrypt(body: bytes, private, auth: bytes) -> bytes:
    """Ce que fait le navigateur, écrit indépendamment du chiffrement du serveur."""
    from app.push import _hkdf, _point
    salt, size, n = body[:16], int.from_bytes(body[16:20], "big"), body[20]
    sender, data = body[21:21 + n], body[21 + n:]
    assert size == 4096 and n == 65
    shared = private.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), sender))
    ikm = _hkdf(auth, shared, b"WebPush: info\0" + _point(private.public_key()) + sender, 32)
    clear = AESGCM(_hkdf(salt, ikm, b"Content-Encoding: aes128gcm\0", 16)).decrypt(
        _hkdf(salt, ikm, b"Content-Encoding: nonce\0", 12), data, None)
    assert clear.endswith(b"\x02")
    return clear[:-1]


@pytest.fixture()
def sent(monkeypatch):
    """Service de notification simulé : garde chaque envoi, répond le code voulu."""
    from app import push
    box = {"calls": [], "code": 201, "first": None}
    monkeypatch.setattr(push, "RETRY_S", 0)

    class Fake:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return None

        async def post(self, url, content, headers):
            box["calls"].append((url, content, headers))
            code = box["first"] if box["first"] and len(box["calls"]) == 1 else box["code"]
            return type("R", (), {"status_code": code})()
    monkeypatch.setattr(push, "http_client", Fake)
    return box


def subscribe(c, endpoint=FCM, locale="fr"):
    from app.push import b64
    private, pub = keypair()
    r = c.post("/api/push/subscribe", headers=H, json={
        "endpoint": endpoint, "keys": {"p256dh": pub, "auth": b64(b"0123456789abcdef")}, "locale": locale})
    return private, r


def pair(c, label="PC de Mamie"):
    code = c.post("/api/enrollments", json={"label": label}, headers=H).json()["code"]
    r = c.post("/api/agent/enroll", json={"code": code, "hostname": "PC", "os": "Windows", "agent_version": "0.2.0"})
    assert r.status_code in (200, 201), r.text
    return r.json()


def wait_for(box, n):
    for _ in range(100):
        if len(box["calls"]) >= n:
            return
        time.sleep(0.02)
    raise AssertionError(f"{len(box['calls'])} envoi(s) au lieu de {n}")


def rows():
    from app import db
    from app.models import PushSubscription
    with db.session_scope() as s:
        return [(r.user_id, r.endpoint) for r in s.query(PushSubscription).all()]


def test_encryption_matches_the_standard_example():
    """Exemple complet de la RFC 8291, annexe A : le message chiffré doit être le même à l'octet près."""
    from app.push import encrypt, unb64
    d = int.from_bytes(unb64("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big")
    out = encrypt(b"When I grow up, I want to be a watermelon",
                  "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
                  "BTBZMqHH6r4Tts7J_aSIgg", salt=unb64("DGv6ra1nlYgDCS1FRnbzlw"),
                  sender=ec.derive_private_key(d, ec.SECP256R1()))
    assert out == unb64(
        "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl9"
        "5bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")


def test_help_request_reaches_the_phone_encrypted_and_signed(client, sent):  # noqa: F811
    from app.push import public_key, unb64
    login(client)
    private, r = subscribe(client)
    assert r.status_code == 200, r.text
    dev = pair(client)
    auth = {"Authorization": f"Bearer {dev['token']}"}
    r = client.post("/api/agent/snapshots", headers=auth, data={"meta": json.dumps({"trigger": "button"})})
    assert r.status_code in (200, 201), r.text
    wait_for(sent, 1)
    url, body, headers = sent["calls"][0]
    assert url == FCM and b"Mamie" not in body
    msg = json.loads(decrypt(body, private, b"0123456789abcdef"))
    assert msg["title"] == "PC de Mamie demande de l'aide" and msg["url"].startswith("/app#/snapshot/")
    # signature du serveur : vérifiable avec la clé donnée au navigateur
    assert client.get("/api/push/key").json()["public_key"] == public_key()
    token = headers["Authorization"].split("t=")[1].split(",")[0]
    head, claims, sig = token.split(".")
    raw = unb64(sig)
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64(public_key())).verify(
        der, f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
    assert json.loads(unb64(claims))["aud"] == "https://fcm.googleapis.com"


def test_message_text_is_never_sent(client, sent):  # noqa: F811
    login(client)
    private, _ = subscribe(client, locale="en")
    dev = pair(client)
    r = client.post("/api/agent/messages", headers={"Authorization": f"Bearer {dev['token']}"},
                    json={"text": "mon code est 4321"})
    assert r.status_code in (200, 201), r.text
    wait_for(sent, 1)
    text = decrypt(sent["calls"][0][1], private, b"0123456789abcdef").decode()
    assert "4321" not in text and "wrote to you" in text


def test_cancelled_subscription_is_forgotten(client, sent):  # noqa: F811
    login(client)
    subscribe(client)
    sent["code"] = 410
    assert client.post("/api/push/test", json={"endpoint": FCM}, headers=H).status_code == 502
    assert rows() == []


def test_a_new_subscription_survives_a_hasty_refusal(client, sent):  # noqa: F811
    """Vu avec Chrome : 410 dans la seconde qui suit l'abonnement, puis tout va bien."""
    login(client)
    subscribe(client)
    sent["first"] = 410
    assert client.post("/api/push/test", json={"endpoint": FCM}, headers=H).status_code == 200
    assert len(rows()) == 1 and len(sent["calls"]) == 2


@pytest.mark.parametrize("bad", [
    "http://fcm.googleapis.com/fcm/send/abcdef", "https://127.0.0.1:8077/api/me/abcdef", "https://evil.example/abcdefgh",
    "https://fcm.googleapis.com.evil.example/abc", "https://fcm.googleapis.com:8443/abcdef",
    "https://user@fcm.googleapis.com/abcdef", "https://evilpush.apple.com/abcdefg", "https://fcm.googleapis.com:x/abcdef"])
def test_server_cannot_be_sent_elsewhere(client, bad):  # noqa: F811
    login(client)
    assert subscribe(client, bad)[1].status_code == 422


def test_invalid_keys_and_anonymous_are_refused(client):  # noqa: F811
    assert client.get("/api/push/key").status_code == 401
    login(client)
    r = client.post("/api/push/subscribe", headers=H, json={"endpoint": FCM, "keys": {"p256dh": "AAAA", "auth": "AAAA"}})
    assert r.status_code == 422
    assert client.post("/api/push/unsubscribe", json={"endpoint": FCM}).status_code == 403      # anti-CSRF


def test_logout_and_other_account(client):  # noqa: F811
    login(client)
    subscribe(client)
    me = client.get("/api/me").json()["id"]
    assert rows() == [(me, FCM)]
    login(client, "other@test.local", "another password!")           # même navigateur, autre compte : il le récupère
    client.post("/api/push/unsubscribe", json={"endpoint": FCM}, headers=H)
    assert rows() == [(me, FCM)]                                      # pas le sien : intact
    assert client.post("/api/push/test", json={"endpoint": FCM}, headers=H).status_code == 404
    subscribe(client)
    assert len(rows()) == 1 and rows()[0][0] != me
    client.post("/api/auth/logout", headers=H)
    assert rows() == []


def test_password_change_silences_other_devices(client):  # noqa: F811
    login(client)
    subscribe(client, "https://web.push.apple.com/ancien-telephone")
    client.cookies.clear()
    login(client)
    subscribe(client)
    r = client.put("/api/me/password", headers=H, json={"current": "correct horse battery", "new": "un nouveau secret long"})
    assert r.status_code == 200, r.text
    assert [e for _, e in rows()] == [FCM]


def test_at_most_ten_devices_and_export(client):  # noqa: F811
    login(client)
    for i in range(12):
        assert subscribe(client, f"https://web.push.apple.com/appareil-{i:02}")[1].status_code == 200
    ends = {e[-2:] for _, e in rows()}
    assert len(ends) == 10 and "11" in ends and "00" not in ends
    from app import db
    from app.compliance import export_zip
    from app.models import User
    with db.session_scope() as s:
        blob = export_zip(s, s.query(User).filter_by(email="robin@test.local").one())
    import io
    import zipfile
    data = json.loads(zipfile.ZipFile(io.BytesIO(blob)).read("help-me-data.json"))
    assert len(data["notifications_on"]) == 10 and "endpoint" not in data["notifications_on"][0]


def test_every_language_is_complete():
    from app.i18n import SUPPORTED
    from app.push import TEXTS, TTL_S, build
    assert set(TEXTS) == set(SUPPORTED)
    for lang in TEXTS:
        for kind in TTL_S:
            assert json.loads(build(kind, "PC", "/app", "t", lang))["title"]


def test_key_is_private_and_stable(client, tmp_path):  # noqa: F811
    from app.push import public_key
    a = public_key()
    assert a == public_key()
    serialization.load_pem_private_key((tmp_path / "push-key.pem").read_bytes(), None)


def test_worker_and_manifest(client):  # noqa: F811
    r = client.get("/sw.js")
    assert r.status_code == 200 and "javascript" in r.headers["content-type"] and r.headers["cache-control"] == "no-cache"
    m = client.get("/app.webmanifest")
    assert m.headers["content-type"].startswith("application/manifest+json") and m.json()["display"] == "standalone"
    for icon in m.json()["icons"]:
        assert client.get(icon["src"]).status_code == 200


# ------------------------------------------------------------------ installeur à part
def publish(rel, version, content):
    rel.mkdir(parents=True, exist_ok=True)
    (rel / "helpme-setup.exe").write_bytes(content)
    (rel / "latest.json").write_text(json.dumps({"version": version, "signature": "s"}), encoding="utf-8")


def test_installer_stays_the_same_when_an_update_is_published(client):  # noqa: F811
    from app.config import get_settings
    from app.releases import keep_installer
    rel = get_settings().releases_dir
    keep_installer()                                            # rien de publié : rien à faire
    assert not (rel / "installer").exists()
    publish(rel, "0.2.0", b"MZ un")
    keep_installer()
    publish(rel, "0.3.0", b"MZ deux")
    keep_installer()                                            # redémarrage : l'installeur gardé n'est pas remplacé
    login(client)
    assert client.get("/api/installer").json()["version"] == "0.2.0"
    assert client.post("/api/installer", json={"label": "PC"}, headers=H).content == b"MZ un"
    dev = pair(client)
    auth = {"Authorization": f"Bearer {dev['token']}"}
    assert client.get("/api/agent/update?version=0.2.0", headers=auth).json()["version"] == "0.3.0"
    assert client.get("/api/agent/update/download", headers=auth).content == b"MZ deux"
