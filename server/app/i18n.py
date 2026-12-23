"""Langues prises en charge. Les textes d'interface sont traduits côté dashboard et côté agent (fichiers JSON) ;
le serveur n'a besoin de la langue que pour le pré-diagnostic par IA, rédigé dans la langue de l'aidant."""
SUPPORTED = {"fr": "français", "en": "English", "es": "español", "de": "Deutsch", "it": "italiano", "pt": "português"}
DEFAULT = "fr"


def normalize_locale(value: str | None) -> str | None:
    if not value:
        return None
    base = value.strip().lower().replace("_", "-").split("-")[0]
    return base if base in SUPPORTED else None


def language_name(locale: str | None) -> str:
    return SUPPORTED.get(normalize_locale(locale) or DEFAULT, SUPPORTED[DEFAULT])
