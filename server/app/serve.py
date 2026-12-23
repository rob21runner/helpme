"""Démarrage du serveur en conteneur (voir Dockerfile), avec les réglages d'une plateforme d'hébergement.

Certaines plateformes n'acceptent que des variables nommées APP_…, et donnent elles-mêmes la base
(DATABASE_URL), le port (PORT) et l'environnement (APP_ENV : test ou production). On les traduit ici :
APP_PUBLIC_URL devient HELPME_PUBLIC_URL, etc. Une variable HELPME_… déjà présente reste prioritaire.
"""
import logging
import os
from collections.abc import MutableMapping

log = logging.getLogger("helpme.serve")

# Adresses privées : le relais de la plateforme, seul à pouvoir joindre le conteneur, y a la sienne.
PRIVATE = "127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"


def translate(env: MutableMapping[str, str]) -> list[str]:
    """Complète env sur place ; renvoie les noms APP_… qui ne correspondent à aucun réglage."""
    from .config import Settings
    unknown = []
    for name in sorted(env):
        if not name.startswith("APP_") or name == "APP_ENV":
            continue
        key = name[4:]
        if key.lower() in Settings.model_fields:
            env.setdefault(f"HELPME_{key}", env[name])
        else:
            unknown.append(name)
    if env.get("DATABASE_URL") and not env.get("HELPME_DATABASE_URL") and not env.get("HELPME_DB_HOST"):
        env["HELPME_DATABASE_URL"] = env["DATABASE_URL"]
        if env.get("APP_ENV"):          # base jointe par un réseau privé de la même machine, sans certificat
            env.setdefault("HELPME_DB_SSLMODE", "prefer")
    if env.get("HELPME_PUBLIC_URL", "").startswith("https://"):
        env.setdefault("HELPME_COOKIE_SECURE", "true")
    if env.get("APP_ENV"):              # adresse réelle des visiteurs, transmise par le proxy de la plateforme
        env.setdefault("FORWARDED_ALLOW_IPS", PRIVATE)
    return unknown


def main() -> None:
    import uvicorn
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for name in translate(os.environ):
        log.warning("%s ne correspond à aucun réglage de Help Me : ignorée", name)
    # un seul processus : la présence en ligne et les prises de contrôle sont gardées en mémoire
    uvicorn.run("app.main:app", host="0.0.0.0", port=int(os.environ.get("PORT") or 8000), proxy_headers=True)


if __name__ == "__main__":
    main()
