"""Administration d'un serveur : vue d'ensemble et comptes aidants."""
from test_flow import client, enroll, login  # noqa: F401

OTHER = ("other@test.local", "another password!")


def _admin(monkeypatch):
    from app import config
    monkeypatch.setenv("HELPME_ADMIN_EMAILS", "robin@test.local")
    config.get_settings.cache_clear()


def test_administration_is_for_admins_only(client, monkeypatch):  # noqa: F811
    _admin(monkeypatch)
    login(client, *OTHER)
    for url in ("/api/admin/overview", "/api/admin/customers", "/api/admin/settings"):
        assert client.get(url).status_code == 403


def test_overview_counts_accounts_and_activity(client, monkeypatch):  # noqa: F811
    _admin(monkeypatch)
    login(client)
    enroll(client)
    o = client.get("/api/admin/overview?days=30").json()
    assert o["users"] == 2 and o["devices"]["total"] == 1
    assert set(o["activity"]) >= {"help_requests", "control_sessions", "messages", "repairs", "diagnoses"}
    assert client.get("/api/admin/overview?days=5").status_code == 422


def test_accounts_can_be_searched_and_opened(client, monkeypatch):  # noqa: F811
    _admin(monkeypatch)
    login(client)
    enroll(client)
    everyone = client.get("/api/admin/customers").json()
    assert everyone["total"] == 2
    found = client.get("/api/admin/customers?q=OTHER@").json()
    assert [u["email"] for u in found["items"]] == [OTHER[0]] and found["total"] == 1
    me = next(u for u in everyone["items"] if u["email"] == "robin@test.local")
    d = client.get(f"/api/admin/customers/{me['id']}").json()
    assert (d["state"], d["devices"]) == ("admin", 1)
    assert client.get("/api/admin/customers/inconnu").status_code == 404
