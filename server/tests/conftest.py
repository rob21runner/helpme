"""Les tests ne lisent jamais server/.env : la configuration du développeur (clés, adresses…) n'influe pas
sur leurs résultats. Chaque test fixe lui-même ce dont il a besoin par variables d'environnement.

Par défaut, ils tournent sur SQLite. Pour les lancer sur PostgreSQL, donner une base réservée aux tests, dont le nom
contient « test » (elle est VIDÉE avant chaque test) :
    HELPME_TEST_DATABASE_URL=postgresql://utilisateur:motdepasse@127.0.0.1/helpme_test uv run pytest
"""
import os

import pytest
from sqlalchemy.engine import make_url

from app.config import Settings, get_settings

Settings.model_config["env_file"] = None
get_settings.cache_clear()
for _name in ("HELPME_DATABASE_URL", "HELPME_DB_HOST", "HELPME_DB_PASSWORD"):    # jamais la vraie base
    os.environ.pop(_name, None)

TEST_URL = os.environ.get("HELPME_TEST_DATABASE_URL", "")
if TEST_URL and "test" not in (make_url(TEST_URL).database or ""):
    raise RuntimeError("HELPME_TEST_DATABASE_URL : le nom de la base doit contenir « test » (elle est vidée)")


@pytest.fixture()
def postgres(monkeypatch):
    """Base PostgreSQL de test, vide ; le test est sauté si elle n'est pas configurée."""
    if not TEST_URL:
        pytest.skip("HELPME_TEST_DATABASE_URL non défini")
    return TEST_URL


@pytest.fixture(autouse=True)
def _database(monkeypatch):
    if not TEST_URL:
        yield
        return
    from app import db
    monkeypatch.setenv("HELPME_DATABASE_URL", TEST_URL)
    get_settings.cache_clear()
    db.reset_for_tests()
    with db.engine().begin() as conn:
        conn.exec_driver_sql("DROP SCHEMA public CASCADE")
        conn.exec_driver_sql("CREATE SCHEMA public")
    yield
    db.reset_for_tests()
    get_settings.cache_clear()
