"""Connexions temps réel : présence des agents et notifications vers le dashboard."""
import asyncio
import logging
from collections import defaultdict

from fastapi import WebSocket

log = logging.getLogger("helpme.realtime")
SEND_TIMEOUT_S = 5.0      # au-delà, le destinataire ne lit plus (réseau perdu, téléphone en veille)


async def send(ws: WebSocket, message: dict) -> bool:
    """Envoi qui n'échoue jamais et ne dure jamais longtemps : un téléphone injoignable ne doit pas retenir la
    demande d'aide de quelqu'un d'autre."""
    try:
        await asyncio.wait_for(ws.send_json(message), SEND_TIMEOUT_S)
        return True
    except Exception:
        return False


async def close(ws: WebSocket, code: int) -> None:
    try:
        await asyncio.wait_for(ws.close(code=code), SEND_TIMEOUT_S)
    except Exception:
        pass


_farewells: set[asyncio.Task] = set()


async def finish(coro) -> None:
    """Mène `coro` à son terme même si la connexion qui l'attend est annulée (coupure, arrêt du serveur) :
    prévenir les aidants qu'un ordinateur est parti, terminer une prise de contrôle…"""
    task = asyncio.create_task(coro)
    _farewells.add(task)
    task.add_done_callback(_farewells.discard)
    await asyncio.shield(task)


class Hub:
    def __init__(self):
        self.agents: dict[str, WebSocket] = {}                       # device_id -> ws
        self.dashboards: dict[str, set[WebSocket]] = defaultdict(set)  # user_id -> ws
        self._lock = asyncio.Lock()

    def is_online(self, device_id: str) -> bool:
        return device_id in self.agents

    async def add_agent(self, device_id: str, ws: WebSocket) -> None:
        async with self._lock:
            old = self.agents.get(device_id)
            self.agents[device_id] = ws
        if old is not None:                       # une seule connexion par appareil
            await close(old, 4001)

    async def remove_agent(self, device_id: str, ws: WebSocket) -> bool:
        async with self._lock:
            if self.agents.get(device_id) is ws:
                del self.agents[device_id]
                return True
        return False

    async def kick_agent(self, device_id: str) -> None:
        ws = self.agents.pop(device_id, None)
        if ws is not None:
            await close(ws, 4003)

    async def to_agent(self, device_id: str, message: dict) -> bool:
        ws = self.agents.get(device_id)
        return ws is not None and await send(ws, message)

    def add_dashboard(self, user_id: str, ws: WebSocket) -> None:
        self.dashboards[user_id].add(ws)

    def is_watching(self, user_id: str) -> bool:
        """Le tableau de bord est-il à l'écran quelque part ? Un onglet oublié derrière un autre ne compte pas."""
        return any(getattr(ws.state, "visible", True) for ws in self.dashboards.get(user_id, ()))

    def remove_dashboard(self, user_id: str, ws: WebSocket) -> None:
        self._forget(user_id, ws)

    def _forget(self, user_id: str, ws: WebSocket) -> None:
        conns = self.dashboards.get(user_id)
        if conns is not None:
            conns.discard(ws)
            if not conns:
                del self.dashboards[user_id]

    async def close_dashboards(self, user_id: str, session_hash: str | None = None) -> None:
        """Déconnexion ou compte supprimé : les connexions temps réel ouvertes ne survivent pas à la session.
        Leur fermeture termine aussi une prise de contrôle en cours (control.dashboard_closed)."""
        for ws in list(self.dashboards.get(user_id, ())):
            if session_hash is None or getattr(ws.state, "session_hash", None) == session_hash:
                self._forget(user_id, ws)
                await close(ws, 4401)

    async def to_user(self, user_id: str, message: dict) -> None:
        conns = list(self.dashboards.get(user_id, ()))
        for ws, ok in zip(conns, await asyncio.gather(*(send(ws, message) for ws in conns))):
            if not ok:
                self._forget(user_id, ws)


hub = Hub()
