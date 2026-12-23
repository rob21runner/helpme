"""Chaque texte affiché a sa traduction dans chaque langue, avec les mêmes {variables}."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import i18n_keys  # noqa: E402


@pytest.mark.parametrize("lang", i18n_keys.LANGS)
def test_dashboard_is_fully_translated(lang):
    assert i18n_keys.missing("web", lang) == []
    assert i18n_keys.bad_placeholders("web", lang) == []


@pytest.mark.parametrize("lang", i18n_keys.LANGS)
def test_agent_is_fully_translated(lang):
    assert i18n_keys.missing("agent", lang) == []
    assert i18n_keys.bad_placeholders("agent", lang) == []
