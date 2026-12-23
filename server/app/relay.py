"""Relais de connexion (TURN) d'une prise en main.

Beaucoup de réseaux mobiles (4G, 5G) et d'entreprise empêchent la connexion directe entre le téléphone de l'aidant et
l'ordinateur aidé. L'image et le son passent alors par un relais, toujours chiffrés de bout en bout : il ne voit que les
adresses IP. Deux façons d'en avoir un, au choix de l'exploitant :
- Cloudflare Realtime TURN : une clé, rien à installer ni à ouvrir ;
- coturn, sur un serveur à soi (option use-auth-secret).
Chaque prise en main reçoit un identifiant temporaire ; la clé et le secret ne quittent jamais ce serveur.
"""
import asyncio
import base64
import hashlib
import hmac
import logging
import time

import httpx

from .config import get_settings

log = logging.getLogger("helpme.relay")

CLOUDFLARE = "https://rtc.live.cloudflare.com/v1/turn/keys"
# Au-delà de quatre adresses, les navigateurs ralentissent : une par façon de passer (UDP, puis TLS sur le port 443,
# qui ressemble à un site web et traverse les réseaux les plus stricts).
CLOUDFLARE_URLS = ("stun:stun.cloudflare.com:3478", "turn:turn.cloudflare.com:3478?transport=udp",
                   "turns:turn.cloudflare.com:443?transport=tcp")
MARGIN_S = 900             # l'accord, la connexion, et de quoi finir proprement
TIMEOUT_S = 4              # la personne aidée attend : sans réponse, on continue sans relais

_transport: httpx.AsyncBaseTransport | None = None     # réseau simulé dans les tests
_tasks: set[asyncio.Task] = set()


def cloudflare_ready() -> bool:
    s = get_settings()
    return bool(s.turn_cloudflare_key_id.strip() and s.turn_cloudflare_token.strip())


def kind() -> str:
    """Relais réglé sur ce serveur : « cloudflare », « coturn », ou rien."""
    s = get_settings()
    return "cloudflare" if cloudflare_ready() else "coturn" if s.turn_urls.strip() and s.turn_secret else ""


def ready() -> bool:
    return bool(kind())


async def _cloudflare(path: str, body: dict | None = None) -> httpx.Response:
    s = get_settings()
    async with httpx.AsyncClient(timeout=TIMEOUT_S, transport=_transport) as c:
        r = await c.post(f"{CLOUDFLARE}/{s.turn_cloudflare_key_id.strip()}/credentials/{path}", json=body or {},
                         headers={"Authorization": f"Bearer {s.turn_cloudflare_token.strip()}"})
    r.raise_for_status()
    return r


def _ttl(limit_s: int) -> int:
    """Durée de vie de l'identifiant : guère plus que la prise en main, pour qu'un identifiant recopié ne serve à rien."""
    ttl = max(60, get_settings().turn_ttl_s)
    return min(ttl, limit_s + MARGIN_S) if limit_s else ttl


def _coturn(session_id: str, limit_s: int) -> dict | None:
    """Méthode « TURN REST » de coturn : identifiant = expiration:session, mot de passe = HMAC-SHA1 du secret."""
    s = get_settings()
    urls = [u.strip() for u in s.turn_urls.split(",") if u.strip()]
    if not urls or not s.turn_secret:
        return None
    username = f"{int(time.time()) + _ttl(limit_s)}:{session_id}"
    digest = hmac.new(s.turn_secret.encode(), username.encode(), hashlib.sha1).digest()
    return {"urls": urls, "username": username, "credential": base64.b64encode(digest).decode()}


def direct_only() -> list[dict]:
    """Sans relais : de quoi trouver un chemin direct, chez le même prestataire que d'habitude."""
    return [{"urls": [CLOUDFLARE_URLS[0]]}] if cloudflare_ready() else get_settings().ice_server_list


async def servers_for(session_id: str, limit_s: int = 0) -> list[dict]:
    """Serveurs de connexion d'une prise en main : STUN, plus le relais s'il y en a un. `limit_s` : durée maximale d'une
    prise en main relayée (0 : sans limite)."""
    s = get_settings()
    if cloudflare_ready():
        try:
            r = await _cloudflare("generate-ice-servers", {"ttl": min(_ttl(limit_s), 172800)})
            out = []
            for entry in r.json()["iceServers"]:
                urls = entry["urls"] if isinstance(entry["urls"], list) else [entry["urls"]]
                if keep := [u for u in urls if u in CLOUDFLARE_URLS]:
                    out.append({**{k: entry[k] for k in ("username", "credential") if k in entry}, "urls": keep})
            if any("credential" in e for e in out):
                return out          # Cloudflare fait aussi le STUN : aucun autre destinataire ne voit d'adresse IP
            log.warning("relais Cloudflare : réponse sans identifiant")
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
            # jamais le corps de la requête ni l'en-tête : ils contiennent la clé
            log.warning("relais Cloudflare indisponible : %s", type(e).__name__
                        + (f" {e.response.status_code}" if isinstance(e, httpx.HTTPStatusError) else ""))
    relay = _coturn(session_id, limit_s)
    return [*s.ice_server_list, *([relay] if relay else [])]


def has_relay(servers: list[dict]) -> bool:
    return any("credential" in e for e in servers)


def revoke(servers: list[dict]) -> None:
    """Prise en main terminée : l'identifiant Cloudflare ne sert plus à rien, même avant son expiration."""
    names = [e["username"] for e in servers if e.get("username") and any(u in CLOUDFLARE_URLS for u in e["urls"])]
    if not names or not cloudflare_ready():
        return

    async def run() -> None:
        for name in names:
            try:
                await _cloudflare(f"{name}/revoke")
            except httpx.HTTPError as e:
                log.info("relais Cloudflare : identifiant non révoqué (%s), il expirera seul", type(e).__name__)

    task = asyncio.create_task(run())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
