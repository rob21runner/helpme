"""Installeur proposé au téléchargement, tenu à part des mises à jour.

    releases/helpme-setup.exe, helpme-agent.exe, latest.json     dernière version : mises à jour des agents installés
    releases/installer/helpme-setup.exe, latest.json             installeur téléchargé depuis le dashboard

Windows (SmartScreen) juge un programme sans certificat sur son empreinte exacte : chaque nouveau fichier repart de
zéro. L'installeur téléchargé reste donc le même d'une version à l'autre et peut gagner sa réputation ; une fois en
place, l'agent se met à jour tout seul. scripts/build-agent.ps1 ne le remplace que sur demande (-NewInstaller) ou si
l'adresse du serveur a changé.
"""
import json
import logging
import os
import shutil

from .config import get_settings

log = logging.getLogger("helpme.releases")
INSTALLER_FILE = "helpme-setup.exe"
META_FILE = "latest.json"


def installer_info() -> dict | None:
    rel = get_settings().releases_dir
    for folder in (rel / "installer", rel):
        exe = folder / INSTALLER_FILE
        if not exe.is_file():
            continue
        try:
            meta = json.loads((folder / META_FILE).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            meta = {}
        return {"version": str(meta.get("version", "")), "size": exe.stat().st_size, "path": exe}
    return None


def keep_installer() -> None:
    """Au démarrage : met de côté l'installeur actuel s'il ne l'est pas encore. Jamais bloquant."""
    rel = get_settings().releases_dir
    kept = rel / "installer"
    if (kept / INSTALLER_FILE).exists() or not (rel / INSTALLER_FILE).is_file() or not (rel / META_FILE).is_file():
        return
    try:
        kept.mkdir(exist_ok=True)
        shutil.copyfile(rel / META_FILE, kept / META_FILE)
        part = kept / "helpme-setup.part"
        shutil.copyfile(rel / INSTALLER_FILE, part)
        os.replace(part, kept / INSTALLER_FILE)        # complet ou absent, jamais à moitié copié
        log.info("Installeur de téléchargement mis à part des mises à jour")
    except OSError as e:
        log.warning("Installeur non mis à part (%s) : la dernière version reste servie", e)
