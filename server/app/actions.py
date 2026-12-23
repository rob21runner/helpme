"""Catalogue fermé des réparations en un clic.

Seules ces actions existent ; l'agent a sa propre liste (et la vérifie de son côté). Aucune commande libre ne
peut être envoyée à un ordinateur, ni par l'aidant ni par le diagnostic automatique.
"""
import re

CATALOG: dict[str, dict] = {
    "close_app": {
        "label": "Fermer un programme bloqué",
        "when": "Un programme ne répond plus ou consomme tout le processeur.",
        "notice": "ferme le programme {app}",
    },
    "restart_explorer": {
        "label": "Relancer la barre des tâches",
        "when": "Barre des tâches, menu Démarrer ou bureau figés ou disparus.",
        "notice": "relance la barre des tâches",
    },
    "clean_temp": {
        "label": "Libérer de la place",
        "when": "Disque système presque plein (fichiers temporaires de plus de 2 jours ; rien d'autre n'est effacé).",
        "notice": "libère de la place sur le disque",
    },
    "flush_dns": {
        "label": "Réparer l'accès aux sites",
        "when": "Internet fonctionne mais des sites ne s'ouvrent plus (vide le cache DNS ; peut nécessiter le module administrateur).",
        "notice": "répare l'accès à internet",
    },
    "restart_spooler": {
        "label": "Débloquer l'impression",
        "when": "Impression bloquée ou file d'attente coincée (nécessite le module administrateur).",
        "notice": "débloque l'imprimante",
    },
    "close_browser": {
        "label": "Fermer le navigateur",
        "when": "Page piégée plein écran (fausse alerte virus, faux support) qui empêche de fermer le navigateur.",
        "notice": "ferme le navigateur internet",
    },
    "restart_pc": {
        "label": "Redémarrer l'ordinateur",
        "when": "En dernier recours : la personne voit un compte à rebours de 2 minutes et peut annuler.",
        "notice": "redémarre l'ordinateur dans 2 minutes",
    },
}

# Jamais ciblés par « Fermer un programme » : processus du système et Help Me lui-même.
PROTECTED = {
    "system", "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe", "svchost.exe",
    "dwm.exe", "explorer.exe", "fontdrvhost.exe", "sihost.exe", "ctfmon.exe", "msmpeng.exe", "securityhealthservice.exe",
    "helpme-agent.exe", "helpme-elevation.exe", "msedgewebview2.exe", "taskhostw.exe", "runtimebroker.exe",
}
_APP_RE = re.compile(r"^[\w .()+-]{1,76}\.exe$", re.IGNORECASE)


def valid_app_name(name: str) -> bool:
    return bool(name) and bool(_APP_RE.match(name)) and name.lower() not in PROTECTED


def normalize_params(kind: str, params: dict) -> dict | None:
    """Paramètres validés d'une action, ou None si l'action est invalide."""
    if kind not in CATALOG:
        return None
    if kind == "close_app":
        app = str((params or {}).get("app", "")).strip()
        return {"app": app} if valid_app_name(app) else None
    return {}
