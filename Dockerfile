# Serveur Help Me (API, dashboard et site). Depuis la racine du dépôt :
#   docker build -t helpme-server .
# Tout ce qui est écrit va dans /data : le reste peut être en lecture seule. Aucun secret dans l'image.
# Images de base figées par leur empreinte : la même révision Git donne toujours le même environnement. Pour les
# mettre à jour : docker buildx imagetools inspect python:3.13-slim
FROM python:3.13-slim@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534 AS build
COPY --from=ghcr.io/astral-sh/uv:0.9@sha256:538e0b39736e7feae937a65983e49d2ab75e1559d35041f9878b7b7e51de91e4 /uv /usr/local/bin/uv
WORKDIR /srv/server
COPY server/pyproject.toml server/uv.lock ./
RUN UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never uv sync --frozen --no-dev --no-cache --compile-bytecode

FROM python:3.13-slim@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PATH=/srv/server/.venv/bin:$PATH HELPME_DATA_DIR=/data
WORKDIR /srv/server
COPY --from=build /srv/server/.venv .venv
COPY LICENSE.md /srv/LICENSE.md
COPY brand/font/dist /srv/brand/font/dist
COPY brand/sounds /srv/brand/sounds
COPY brand/logo /srv/brand/logo
COPY server/app app
# COPY garde les droits des sources, parfois réservées à root sur le serveur : on les rend lisibles, sans
# droit d'écriture, après la compilation (les .pyc reprennent les droits de leur source).
RUN python -m compileall -q app && chmod -R a+rX,go-w /srv/server/app /srv/brand && chmod a+r /srv/LICENSE.md \
 && mkdir /data && chown 10001:10001 /data
USER 10001:10001
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=4s --start-period=30s CMD ["python", "-c", "import os, urllib.request as u; u.urlopen('http://127.0.0.1:' + (os.environ.get('PORT') or '8000') + '/healthz', timeout=3)"]
CMD ["python", "-m", "app.serve"]
