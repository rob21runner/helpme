"""Envoi des pages HTML : Cloudflare ne les modifie pas, et le serveur les compresse.

Cloudflare ajoute à chaque page un script de détection des robots. Il change à chaque visite, donc notre politique de
sécurité (script-src 'self') le bloque et la console affiche une erreur ; s'il passait, il poserait un cookie de plus que
ceux annoncés sur le site. « no-transform » lui demande de livrer la page telle quelle. Il ne la compresse alors plus :
c'est fait ici. Les pages sont les mêmes pour tous et ne contiennent aucun secret, la compression ne révèle donc rien.
"""
import gzip
from functools import lru_cache

from starlette.datastructures import Headers, MutableHeaders


@lru_cache(maxsize=128)
def _gzip(body: bytes) -> bytes:
    return gzip.compress(body, 9, mtime=0)


class HtmlDelivery:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        accepts = "gzip" in Headers(scope=scope).get("accept-encoding", "").lower()
        held, chunks = None, []

        async def deliver(message):
            nonlocal held
            if message["type"] == "http.response.start":
                headers = MutableHeaders(raw=message["headers"])
                if headers.get("content-type", "").startswith("text/html"):
                    headers["Cache-Control"] = ", ".join(filter(None, [headers.get("cache-control"), "no-transform"]))
                    headers.add_vary_header("Accept-Encoding")
                    if accepts and "content-encoding" not in headers:
                        held = message          # la taille n'est connue qu'une fois la page entière compressée
                        return
                return await send(message)
            if held is None:
                return await send(message)
            chunks.append(message.get("body", b""))
            if message.get("more_body"):
                return
            body = b"".join(chunks)
            if body:
                body = _gzip(body)
                headers = MutableHeaders(raw=held["headers"])
                headers["Content-Encoding"], headers["Content-Length"] = "gzip", str(len(body))
            await send(held)
            await send({"type": "http.response.body", "body": body})

        await self.app(scope, receive, deliver)
