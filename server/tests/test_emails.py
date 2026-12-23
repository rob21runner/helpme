"""E-mails transactionnels : mêmes messages et variables dans les six langues, un seul envoi par événement."""
import re

import pytest
from test_flow import H, client, login  # noqa: F401

from app import emails
from app.i18n import SUPPORTED

VARS = re.compile(r"\{(\w+)\}")


@pytest.fixture
def mails(monkeypatch):
    from app import mailer
    sent = []

    async def fake(to, subject, body):
        sent.append((to, subject, body))
        return True
    monkeypatch.setattr(mailer, "send", fake)
    return sent


def test_every_message_exists_in_every_language():
    for kind, by_lang in emails.TEXTS.items():
        assert set(by_lang) == set(SUPPORTED), kind
        ref = [sorted(VARS.findall(p)) for p in by_lang["fr"][1]]
        for lang, (subject, parts) in by_lang.items():
            assert subject and "Help Me" in subject, (kind, lang)
            assert [sorted(VARS.findall(p)) for p in parts] == ref, (kind, lang)
    tables = [emails.HELLO]
    assert all(set(table) == set(SUPPORTED) for table in tables)


@pytest.mark.parametrize("name", ["Gagnez sur http://arnaque.test", "www.arnaque.test", "a@b.test"])
def test_a_name_never_carries_a_link(name):
    assert "arnaque" not in emails.compose("verify", "fr", name, link="L")[1] and "@" not in emails.compose("verify", "en", name, link="L")[1]


def test_html_version_is_escaped_and_carries_the_dot(client):  # noqa: F811
    from app import mailer
    from app.config import get_settings
    link = get_settings().public_url.rstrip("/") + "/app"
    out = mailer.to_html(emails.compose("welcome", "fr", "<b>Zoé</b>", link=link)[1].replace("Bonjour,", "Bonjour <b>Zoé</b>,"))
    assert "<b>" not in out and "&lt;b&gt;Zoé" in out and f'<a href="{link}"' in out
    assert 'Help Me<span style="color:#a3c7e4">.</span>' in out


def test_the_real_message_has_text_and_html(monkeypatch, client):  # noqa: F811
    from app import mailer
    got = []

    class Smtp:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def starttls(self): pass
        def send_message(self, m): got.append(m)
    monkeypatch.setattr(mailer.smtplib, "SMTP", Smtp)
    monkeypatch.setenv("HELPME_SMTP_FROM", "aide@test.local")
    from app import config
    config.get_settings.cache_clear()
    mailer._send("a@test.local", *emails.compose("welcome", "de", "Zoé", link="L"))
    assert [p.get_content_type() for p in got[0].iter_parts()] == ["text/plain", "text/html"]


def test_expired_signups_and_links_are_purged(client):  # noqa: F811
    from datetime import timedelta

    from app import compliance
    from app import db as dbm
    from app.models import OAuthState, PendingSignup, now
    s = next(dbm.get_db())
    old, later = now() - timedelta(minutes=1), now() + timedelta(hours=1)
    s.add(PendingSignup(token_hash="a" * 64, email="a@test.local", name="A", expires_at=old))
    s.add(PendingSignup(token_hash="b" * 64, email="b@test.local", name="B", expires_at=later))
    s.add(OAuthState(state_hash="c" * 64, provider="discord", verifier="v", nonce="n", go="", expires_at=old))
    s.commit()
    compliance.purge(s)
    assert [p.email for p in s.query(PendingSignup)] == ["b@test.local"] and s.query(OAuthState).count() == 0
    s.close()
