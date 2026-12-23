"""Notifications externes optionnelles. Le secret du webhook vit côté serveur, jamais dans l'agent."""
import logging

import httpx

from .config import get_settings

log = logging.getLogger("helpme.notify")


async def discord_alert(device_label: str, active_window: str, snapshot_url: str) -> None:
    url = get_settings().discord_webhook
    if not url:
        return
    payload = {"embeds": [{
        "title": f"🛟 {device_label} demande de l'aide",
        "description": f"Fenêtre active : {active_window or '—'}\n[Ouvrir la capture]({snapshot_url})",
        "color": 0xA3C7E4,
    }]}
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            r = await client.post(url, json=payload)
            if r.status_code >= 300:
                log.warning("Discord webhook: HTTP %s", r.status_code)
    except Exception as e:      # jamais d'échec pour la personne aidée à cause d'une notification
        log.warning("Discord webhook: %s", e)


async def discord_message_alert(device_label: str, url: str) -> None:
    """Prévient qu'un message est arrivé, sans jamais en recopier le contenu (il reste privé)."""
    hook = get_settings().discord_webhook
    if not hook:
        return
    payload = {"embeds": [{"title": f"💬 {device_label} vous a écrit", "description": f"[Lire le message]({url})",
                           "color": 0xB7E1CD}]}
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            await client.post(hook, json=payload)
    except Exception as e:      # jamais d'échec pour la personne aidée à cause d'une notification
        log.warning("Discord webhook: %s", e)


async def discord_security_alert(device_label: str, title: str, url: str) -> None:
    hook = get_settings().discord_webhook
    if not hook:
        return
    payload = {"embeds": [{"title": f"⚠️ {device_label} : alerte de sécurité", "description": f"{title}\n[Voir]({url})",
                           "color": 0xD70015}]}
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            await client.post(hook, json=payload)
    except Exception as e:      # jamais d'échec pour la personne aidée à cause d'une notification
        log.warning("Discord webhook: %s", e)
