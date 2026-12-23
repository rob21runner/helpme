"""Prise de contrôle à distance : relais de signalisation WebRTC entre un onglet du dashboard et un agent.

Le serveur ne voit jamais l'image, le son ni les frappes : ils passent en pair-à-pair (chiffrés DTLS-SRTP).
Il ne fait que relayer l'établissement de la connexion, et seulement :
  - entre l'onglet de l'aidant qui a fait la demande et un appareil qui lui appartient ;
  - après l'accord explicite de la personne aidée (fenêtre « Oui, j'accepte » sur son écran).
Chaque session est journalisée (table control_sessions).
"""
import asyncio
import logging
import math
import re
import time
from dataclasses import dataclass, field

from fastapi import WebSocket

from . import relay, relay_usage
from .config import get_settings
from .db import get_db
from .models import ControlSession, Device, User, new_id, now
from .realtime import hub, send
from .sharing import is_member

log = logging.getLogger("helpme.control")
MAX_SIGNAL_BYTES = 64_000
# Relais : l'onglet de l'aidant dit par où passe la connexion, le temps se compte ici, à l'horloge du serveur.
TICK_S = 20
SILENCE_S = 60                  # toujours rien dit une minute après l'accord : compté comme relayé
WARN_S = 300                    # l'aidant est prévenu avant la coupure
MAX_BYTES_S = 1_500_000         # 12 Mbit/s : l'agent n'envoie pas la moitié
_clock = time.monotonic         # remplacée dans les tests


@dataclass
class Live:
    id: str
    user_id: str
    device_id: str
    dashboard: WebSocket
    state: str = "pending"                 # pending -> active -> (supprimée)
    timer: asyncio.Task | None = field(default=None, repr=False)
    ice_servers: list[dict] = field(default_factory=list, repr=False)      # contient un identifiant temporaire
    # relais : « ok » (proposé), « none » (pas de relais ici), « blocked » ou « month » (refusé, voir relay_usage.py)
    relay: str = "none"
    limit_s: int = 0                       # durée relayée maximale (0 : sans limite)
    relayed: bool | None = None            # par où passe la connexion ; None : pas encore dit
    mark: float = 0.0                      # dernier relevé
    relay_s: float = 0.0                   # temps relayé
    relay_bytes: int = 0
    saved_s: int = 0                       # déjà enregistré
    saved_bytes: int = 0
    warned: bool = False
    watch: asyncio.Task | None = field(default=None, repr=False)


class Control:
    def __init__(self):
        self.sessions: dict[str, Live] = {}

    def by_device(self, device_id: str) -> Live | None:
        return next((s for s in self.sessions.values() if s.device_id == device_id), None)

    # ------------------------------------------------------------------ messages du dashboard
    async def from_dashboard(self, user: User, ws: WebSocket, msg: dict) -> None:
        kind = msg.get("type")
        if kind == "control.request":
            await self._request(user, ws, str(msg.get("device_id", "")))
            return
        s = self.sessions.get(str(msg.get("session", "")))
        if s is None or s.user_id != user.id or s.dashboard is not ws:
            return
        if kind == "control.signal" and s.state == "active" and _small(msg.get("data")):
            await hub.to_agent(s.device_id, {"type": "control.signal", "session": s.id, "data": msg["data"]})
        elif kind == "control.path" and s.state == "active" and isinstance(msg.get("relay"), bool):
            size = msg.get("bytes")
            self._measure(s, msg["relay"], size if isinstance(size, int) else 0)
        elif kind == "control.end":
            if msg.get("reason") == "network":
                # Connexion jamais établie : de quoi comprendre pourquoi (navigateur, types de connexion essayés),
                # sans adresse IP ni nom.
                detail = re.sub(r"[^\w ,:/.+-]", "", str(msg.get("detail") or ""), flags=re.ASCII)[:160]
                log.warning("Prise de contrôle %s : connexion impossible (%s ; relais : %s)", s.id, detail or "?",
                            "oui" if relay.has_relay(s.ice_servers) else "non")
            await self.end(s.id, "network" if msg.get("reason") == "network" else "helper", notify_dashboard=False)

    async def _request(self, user: User, ws: WebSocket, device_id: str) -> None:
        db = next(get_db())
        try:
            d = db.get(Device, device_id)
            if d is None or d.revoked_at is not None or not is_member(db, user, d):
                return await _send(ws, {"type": "control.error", "device_id": device_id, "reason": "not_found"})
            if not hub.is_online(device_id):
                return await _send(ws, {"type": "control.error", "device_id": device_id, "reason": "offline"})
            if self.by_device(device_id):
                return await _send(ws, {"type": "control.error", "device_id": device_id, "reason": "busy"})
            row = ControlSession(id=new_id(), user_id=user.id, device_id=device_id)
            db.add(row)
            db.commit()
            s = Live(id=row.id, user_id=user.id, device_id=device_id, dashboard=ws)
            if relay.ready():
                owner = db.get(User, user.id)
                s.relay, s.limit_s = relay_usage.state(db, owner), relay_usage.session_limit_s(db, owner)
        finally:
            db.close()
        self.sessions[s.id] = s
        s.timer = asyncio.create_task(self._expire(s.id))
        log.info("Prise de contrôle demandée : session %s, appareil %s", s.id, device_id)
        s.ice_servers = await relay.servers_for(s.id, s.limit_s) if s.relay in ("ok", "none") else relay.direct_only()
        if s.relay == "ok" and not relay.has_relay(s.ice_servers):
            s.relay = "none"                     # relais en panne : on tente en direct
        if s.id not in self.sessions:            # l'aidant est parti pendant qu'on préparait le relais
            relay.revoke(s.ice_servers)
            return
        ok = await hub.to_agent(device_id, {"type": "control.request", "session": s.id, "helper_name": user.name,
                                            "ice_servers": s.ice_servers})
        if not ok:
            await self.end(s.id, "offline")
            return
        await _send(ws, {"type": "control.pending", "session": s.id, "device_id": device_id})

    async def _expire(self, session_id: str) -> None:
        await asyncio.sleep(get_settings().control_request_timeout_s)
        s = self.sessions.get(session_id)
        if s and s.state == "pending":
            await self.end(session_id, "timeout")

    # ------------------------------------------------------------------ messages de l'agent
    async def from_agent(self, device_id: str, msg: dict) -> None:
        s = self.sessions.get(str(msg.get("session", "")))
        if s is None or s.device_id != device_id:
            return
        kind = msg.get("type")
        if kind == "control.answer" and s.state == "pending":
            if msg.get("accepted") is True:
                s.state = "active"
                if s.timer:
                    s.timer.cancel()
                _update(s.id, accepted_at=now())
                log.info("Prise de contrôle acceptée : session %s", s.id)
                if s.relay == "ok":
                    s.mark = _clock()
                    s.watch = asyncio.create_task(self._watch(s))
                await _send(s.dashboard, {"type": "control.answer", "session": s.id, "accepted": True,
                                          "ice_servers": s.ice_servers, "relay": s.relay,
                                          "relay_minutes": s.limit_s // 60})
            else:
                await self.end(s.id, "declined", notify_agent=False)
        elif kind == "control.signal" and s.state == "active" and _small(msg.get("data")):
            await _send(s.dashboard, {"type": "control.signal", "session": s.id, "data": msg["data"]})
        elif kind == "control.end":
            await self.end(s.id, str(msg.get("reason") or "helped")[:40], notify_agent=False)

    # ------------------------------------------------------------------ temps passé par le relais
    def _measure(self, s: Live, relayed: bool | None = None, size: int = 0) -> None:
        """Relevé : le temps écoulé depuis le précédent est relayé ou non, selon ce que l'on savait jusqu'ici."""
        if s.relay != "ok" or s.state != "active":
            return
        t = _clock()
        if relayed is None and s.relayed is None:
            if t - s.mark < SILENCE_S:
                return
            relayed = True
        if s.relayed if s.relayed is not None else relayed:
            s.relay_s += t - s.mark
            # ce que dit l'onglet, dans la limite de ce qui a pu passer pendant ce temps
            s.relay_bytes = min(s.relay_bytes + max(0, size), int(s.relay_s * MAX_BYTES_S))
        s.mark = t
        if relayed is not None:
            s.relayed = relayed
        self._save_relay(s)

    def _save_relay(self, s: Live) -> None:
        seconds, size = int(s.relay_s) - s.saved_s, s.relay_bytes - s.saved_bytes
        if seconds < 1:
            return
        db = next(get_db())
        try:
            relay_usage.add(db, s.user_id, seconds, size, first=s.saved_s == 0)
        except Exception:                        # compter ne doit jamais interrompre une aide ; réessayé au prochain relevé
            log.exception("relais : relevé non enregistré")
            return
        finally:
            db.close()
        s.saved_s += seconds
        s.saved_bytes += size

    async def _watch(self, s: Live) -> None:
        while s.id in self.sessions:
            await asyncio.sleep(TICK_S)
            await self._check(s)

    async def _check(self, s: Live) -> None:
        """Relevé régulier : prévient l'aidant avant la limite, puis arrête la prise en main relayée."""
        if s.id not in self.sessions:
            return
        self._measure(s)
        if not s.limit_s or not s.relayed:
            return
        left = s.limit_s - s.relay_s
        if left <= 0:
            await self.end(s.id, "relay_limit")
        elif left <= min(WARN_S, s.limit_s / 2) and not s.warned:
            s.warned = True
            await _send(s.dashboard, {"type": "control.relay", "session": s.id, "minutes": math.ceil(left / 60)})

    async def relay_blocked(self, user_id: str) -> None:
        """L'administrateur vient de suspendre cet aidant : sa connexion relayée s'arrête, une connexion directe continue."""
        for s in [s for s in self.sessions.values() if s.user_id == user_id and s.relay == "ok"]:
            if s.state == "active" and s.relayed is False:
                self._measure(s)
                s.relay = "blocked"
                relay.revoke(s.ice_servers)
            else:
                await self.end(s.id, "relay_blocked")

    # ------------------------------------------------------------------ fin de session
    async def end(self, session_id: str, reason: str, notify_agent: bool = True, notify_dashboard: bool = True) -> None:
        s = self.sessions.pop(session_id, None)
        if s is None:
            return
        self._measure(s)
        if s.watch and s.watch is not asyncio.current_task():
            s.watch.cancel()
        if s.timer and s.timer is not asyncio.current_task():
            s.timer.cancel()      # jamais elle-même : à l'expiration, elle s'arrêterait avant de prévenir les deux côtés
        _update(s.id, ended_at=now(), end_reason=reason)
        relay.revoke(s.ice_servers)
        log.info("Prise de contrôle terminée : session %s (%s)", s.id, reason)
        msg = {"type": "control.ended", "session": s.id, "device_id": s.device_id, "reason": reason}
        if notify_agent:
            await hub.to_agent(s.device_id, msg)
        if notify_dashboard:
            await _send(s.dashboard, msg)

    async def end_for_user(self, user_id: str, device_id: str | None = None, reason: str = "access_removed") -> None:
        """Accès retiré (aidant retiré, compte supprimé) : sa prise de contrôle s'arrête tout de suite."""
        for s in [s for s in self.sessions.values()
                  if s.user_id == user_id and (device_id is None or s.device_id == device_id)]:
            await self.end(s.id, reason)

    async def dashboard_closed(self, ws: WebSocket) -> None:
        for s in [s for s in self.sessions.values() if s.dashboard is ws]:
            await self.end(s.id, "helper_gone", notify_dashboard=False)

    async def agent_closed(self, device_id: str) -> None:
        for s in [s for s in self.sessions.values() if s.device_id == device_id]:
            await self.end(s.id, "device_gone", notify_agent=False)


def _small(data) -> bool:
    import json
    try:
        return data is not None and len(json.dumps(data)) <= MAX_SIGNAL_BYTES
    except (TypeError, ValueError):
        return False


async def _send(ws: WebSocket, message: dict) -> None:
    await send(ws, message)


def _update(session_id: str, **values) -> None:
    db = next(get_db())
    try:
        row = db.get(ControlSession, session_id)
        if row is not None:
            for k, v in values.items():
                setattr(row, k, v)
            db.commit()
    finally:
        db.close()


control = Control()
