import asyncio
import json
import logging
import mimetypes
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Request, status
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import DataError, SQLAlchemyError
from sqlalchemy.orm import Session

from .assets import Assets, cache_control, html_file
from .config import get_settings
from .db import get_db, init_db
from .html_delivery import HtmlDelivery
from . import accounts, compliance, diagnosis, legal, releases, setup
from .routes import (account, admin, admin_manage, agent, auth, care, devices, messages, notifications, password,
                     registration, sharing)
from .routes import push as push_routes
from .version import build_id

WEB = Path(__file__).parent / "web"
BRAND = Path(__file__).resolve().parents[2] / "brand"
mimetypes.add_type("font/woff2", ".woff2")          # inconnu de certaines images Linux

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
# httpx écrit chaque adresse appelée en entier : celle d'un webhook ou d'un appareil à prévenir est un secret
logging.getLogger("httpx").setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    releases.keep_installer()
    accounts.create_first_user()
    setup.start()
    diagnosis.fail_interrupted()
    purge = asyncio.create_task(compliance.purge_loop())     # durées de conservation (RGPD)
    yield
    purge.cancel()


# La documentation de l'API (et son schéma) n'est pas publique : elle décrit toutes les routes à un attaquant.
# HELPME_API_DOCS=true l'ouvre, par exemple en développement.
_docs = get_settings().api_docs
app = FastAPI(title="Help Me", version="0.1.0", lifespan=lifespan, docs_url="/api/docs" if _docs else None,
              redoc_url=None, openapi_url="/api/openapi.json" if _docs else None)


class _TooLarge(Exception):
    pass


class BodyLimit:
    """Refuse tout corps de requête trop gros AVANT qu'il soit lu : FastAPI lit le corps (formulaire, JSON) avant
    de vérifier la connexion, donc sans cette limite n'importe qui pourrait remplir le disque ou la mémoire avec
    un envoi de plusieurs Go. Taille annoncée (Content-Length) ou corps envoyé par morceaux : les deux sont comptés."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit = get_settings().max_body_bytes
        declared = dict(scope.get("headers") or []).get(b"content-length")
        if declared is not None:
            if not declared.isdigit():
                return await self._refuse(send, 400, "Longueur de requête invalide")
            if int(declared) > limit:
                return await self._refuse(send, 413, "Fichier trop volumineux")
        received, started, too_large = 0, False, False

        async def counted_receive():
            nonlocal received, too_large
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    too_large = True
                    raise _TooLarge()
            return message

        async def watched_send(message):
            nonlocal started
            if too_large and not started:
                # FastAPI transforme l'erreur de lecture en « 400 corps illisible » : la vraie raison est la taille
                started = True
                return await self._refuse(send, 413, "Fichier trop volumineux")
            if too_large:
                return            # suite de la réponse remplacée
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self.app(scope, counted_receive, watched_send)
        except _TooLarge:
            if not started:
                await self._refuse(send, 413, "Fichier trop volumineux")

    @staticmethod
    async def _refuse(send, code: int, detail: str):
        body = json.dumps({"detail": detail}).encode()
        await send({"type": "http.response.start", "status": code,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                                (b"connection", b"close")]})
        await send({"type": "http.response.body", "body": body})


@app.exception_handler(DataError)
async def unusable_value(request: Request, exc: DataError):
    """Valeur refusée par PostgreSQL (caractère nul, texte trop long, nombre trop grand) : la demande est en
    cause, pas le serveur."""
    logging.getLogger("helpme").warning("%s %s : valeur refusée par la base (%s)", request.method, request.url.path,
                                        type(exc.orig).__name__)
    return JSONResponse({"detail": "Valeur invalide"}, status.HTTP_422_UNPROCESSABLE_ENTITY)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    h = response.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("X-Frame-Options", "DENY")
    h.setdefault("X-Robots-Tag", "noindex")
    h.setdefault("Referrer-Policy", "no-referrer")
    h.setdefault("Permissions-Policy", "camera=(), geolocation=()")
    if get_settings().cookie_secure:        # production en HTTPS : le navigateur refuse ensuite le HTTP
        h.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    # Fichiers à l'adresse versionnée : gardés un an. Code sans empreinte : revérifié à chaque chargement (assets.py).
    if response.status_code in (200, 206, 304) and (cache := cache_control(request.url.path, request.query_params.get("v"))):
        h.setdefault("Cache-Control", cache)
    styles = "'self'"
    if not (_docs and request.url.path.startswith("/api/docs")):
        h.setdefault("Content-Security-Policy",
                     f"default-src 'self'; img-src 'self' data: blob:; style-src {styles}; script-src 'self'; "
                     f"connect-src {_connect_src()}; media-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'; "
                     "form-action 'self'; object-src 'none'")
    return response


def _connect_src() -> str:
    """Connexions permises à la page : le serveur lui-même et son temps réel (WebSocket), rien d'autre.
    'self' couvre déjà ws/wss sur la même adresse dans les navigateurs récents ; l'adresse publique est ajoutée
    pour les plus anciens, au lieu d'autoriser n'importe quel serveur WebSocket (ws: wss:)."""
    u = urlsplit(get_settings().public_url)
    if u.scheme not in ("http", "https") or not u.netloc:
        return "'self'"
    return f"'self' {'wss' if u.scheme == 'https' else 'ws'}://{u.netloc}"


app.add_middleware(HtmlDelivery)
app.add_middleware(BodyLimit)       # le plus à l'extérieur : rien n'est lu au-delà de la limite

app.include_router(auth.router)
app.include_router(registration.router)
app.include_router(password.router)
app.include_router(account.router)
app.include_router(legal.router)
app.include_router(devices.router)
app.include_router(devices.ws_router)
app.include_router(agent.router)
app.include_router(messages.router)
app.include_router(care.router)
app.include_router(push_routes.router)
app.include_router(notifications.router)
app.include_router(admin.router)
app.include_router(admin_manage.router)
app.include_router(sharing.router)
app.include_router(agent.ws_router)

app.mount("/assets", Assets(directory=WEB / "assets"), name="assets")
app.mount("/brand/font", Assets(directory=BRAND / "font" / "dist"), name="font")
app.mount("/brand/sounds", Assets(directory=BRAND / "sounds"), name="sounds")
app.mount("/brand/logo", Assets(directory=BRAND / "logo"), name="logo")


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return FileResponse(BRAND / "logo" / "favicon.ico")


@app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
def index():
    return html_file(WEB / "index.html")


@app.get("/app", include_in_schema=False)
def dashboard():
    return html_file(WEB / "index.html")


@app.get("/sw.js", include_in_schema=False)
def service_worker():
    """À la racine : un service worker ne reçoit les notifications que des pages situées sous son adresse."""
    return FileResponse(WEB / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@app.get("/app.webmanifest", include_in_schema=False)
def web_manifest():
    """Permet « Ajouter à l'écran d'accueil », obligatoire sur iPhone pour recevoir des notifications."""
    return FileResponse(WEB / "app.webmanifest", media_type="application/manifest+json", headers={"Cache-Control": "no-cache"})


@app.get("/login", include_in_schema=False)
def login_page():
    return html_file(WEB / "login.html")


@app.get("/healthz", include_in_schema=False)
def healthz(db: Session = Depends(get_db)):
    """État réel, base comprise : une version qui ne joint pas sa base ne doit pas passer pour saine."""
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError as e:
        logging.getLogger("helpme").error("Base de données injoignable (%s)", type(e).__name__)
        return JSONResponse({"ok": False, "database": "unavailable", "build": build_id()},
                            status.HTTP_503_SERVICE_UNAVAILABLE)
    return {"ok": True, "database": "ok", "build": build_id()}
