"""Fichiers statiques (styles, scripts, polices, images) : adresse versionnée et cache long.

Chaque adresse écrite dans une page reçoit l'empreinte du fichier (/assets/app.css?v=1a2b3c4d5e). Le navigateur et
Cloudflare peuvent alors la garder un an : un fichier modifié change d'adresse, la nouvelle version arrive donc tout de
suite. Sans empreinte, Cloudflare gardait les styles et scripts 4 h, même avec « no-cache ».
Les feuilles de style sont servies allégées (sans commentaires) ; les sources restent lisibles.
"""
import hashlib
import re
from functools import lru_cache
from pathlib import Path

from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers

APP = Path(__file__).resolve().parent
BRAND = APP.parents[1] / "brand"
ROOTS = {"/assets/": APP / "web" / "assets",
         "/brand/font/": BRAND / "font" / "dist", "/brand/logo/": BRAND / "logo", "/brand/sounds/": BRAND / "sounds"}
IMMUTABLE = "public, max-age=31536000, immutable"

CODE = tuple(prefix for prefix in ROOTS if prefix.endswith("/assets/"))

_URL = re.compile(r"""(?<=["'( ])((?:""" + "|".join(ROOTS) + r""")[\w./-]+\.\w+)(?=["') ])""")


def _file(url: str) -> Path | None:
    for prefix, root in ROOTS.items():
        if url.startswith(prefix):
            path = (root / url[len(prefix):]).resolve()
            return path if path.is_relative_to(root) and path.is_file() else None
    return None


@lru_cache(maxsize=512)
def _digest(path: Path, mtime: int) -> str:
    data = _light(path, mtime) if is_light(path) else path.read_bytes()
    return hashlib.sha256(data).hexdigest()[:10]


def version(url: str) -> str | None:
    """Empreinte du fichier servi à cette adresse, ou None s'il n'existe pas."""
    path = _file(url)
    return _digest(path, path.stat().st_mtime_ns) if path else None


def versioned(markup: str) -> str:
    """Ajoute l'empreinte aux adresses de fichiers d'une page ou d'une feuille de style."""
    def add(m: re.Match) -> str:
        v = version(m.group(1))
        return f"{m.group(1)}?v={v}" if v else m.group(1)
    return _URL.sub(add, markup)


# ------------------------------------------------------------------ version allégée
def is_light(path: Path) -> bool:
    return path.suffix == ".css"


def minify_css(css: str) -> str:
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    css = re.sub(r"\s+", " ", css)
    return re.sub(r" ?([{};,]) ?|(?<=:) ", lambda m: m.group(1) or "", css).replace(";}", "}").strip()


@lru_cache(maxsize=64)
def _light(path: Path, mtime: int) -> bytes:
    source = path.read_text(encoding="utf-8")
    return versioned(minify_css(source)).encode()


def light(path: Path) -> bytes:
    return _light(path, path.stat().st_mtime_ns)


class Assets(StaticFiles):
    """Fichiers statiques ; les styles partent dans leur version allégée."""

    def file_response(self, full_path, stat_result, scope, status_code=200):
        path = Path(full_path)
        if not is_light(path):
            return super().file_response(full_path, stat_result, scope, status_code)
        body = light(path)
        etag = f'"{hashlib.sha256(body).hexdigest()[:16]}"'
        known = Headers(scope=scope).get("if-none-match", "")
        if etag in [t.strip().removeprefix("W/") for t in known.split(",")]:
            return Response(status_code=304, headers={"ETag": etag})
        return Response(body, media_type="text/css" if path.suffix == ".css" else "text/javascript", headers={"ETag": etag})


def cache_control(path: str, v: str | None) -> str | None:
    """Un an pour une adresse à la bonne empreinte ; sinon le code est revérifié à chaque chargement."""
    if v and path.startswith(tuple(ROOTS)) and v == version(path):
        return IMMUTABLE
    if v or path.startswith(CODE) and path.endswith((".js", ".css", ".json")):
        return "no-cache"
    return None


def html_file(path: Path) -> HTMLResponse:
    return HTMLResponse(versioned(path.read_text(encoding="utf-8")), headers={"Cache-Control": "no-cache"})
