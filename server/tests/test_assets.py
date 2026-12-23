"""Fichiers statiques : adresses versionnées, cache d'un an, styles intégrés autorisés par leur seule empreinte."""
import re

from test_flow import client as server  # noqa: F401

from app import assets

PAGES = ["/login", "/app", "/legal/privacy"]
SHEETS = ["web/assets/app.css", "web/assets/legal.css"]

URL = re.compile(r'(?<=["\'( ])(/(?:site/(?:assets|media)|assets|brand/\w+)/[\w./-]+\.\w+)(\?v=\w+)?(?=["\') ])')


def test_every_asset_url_is_versioned_and_kept_one_year(server):  # noqa: F811
    seen = set()
    for page in PAGES:
        text = server.get(page).text
        for path, v in URL.findall(re.sub(r'<script type="application/ld\+json">.*?</script>', "", text, flags=re.S)):
            assert v, (page, path)
            seen.add(path + v)
    css = server.get("/assets/app.css").text
    seen |= {p + v for p, v in URL.findall(css)}
    assert len(seen) > 25 and any(".woff2?v=" in u for u in seen)
    for url in seen:
        r = server.head(url)
        assert r.status_code == 200 and r.headers["cache-control"] == assets.IMMUTABLE, url


def test_unversioned_or_wrong_version_is_never_kept(server):  # noqa: F811
    for url in ("/assets/app.css", "/assets/app.js", "/assets/app.css?v=0000000000", "/brand/logo/helpme-buoy.svg?v=1"):
        assert server.get(url).headers["cache-control"] == "no-cache", url
    assert "immutable" not in server.get("/assets/rien.css?v=1").headers.get("cache-control", "")
    assert assets.version("/assets/../../config.py") is None
    r = server.get("/assets/app.css")
    assert server.get("/assets/app.css", headers={"if-none-match": r.headers["etag"]}).status_code == 304


def test_light_files_keep_their_meaning():
    for css in SHEETS:
        text = (assets.APP / css).read_text(encoding="utf-8")
        light = assets.minify_css(text)
        assert "/*" not in light and light.count("{") == light.count("}") == re.sub(r"/\*.*?\*/", "", text, flags=re.S).count("{")
    assert assets.minify_css("a :hover , b { color : red ; width: calc(1px + 2px) }") == "a :hover,b{color :red;width:calc(1px + 2px)}"


def test_pages_reach_the_visitor_untouched_and_compressed(server):  # noqa: F811
    """« no-transform » : Cloudflare n'ajoute pas son script, que la CSP bloquerait. Il ne compresse alors plus la
    page : le serveur le fait. Le reste (images, vidéos, API) garde son envoi normal."""
    for page in PAGES:
        r = server.get(page, headers={"accept": "text/html"})
        assert r.headers["cache-control"] == "no-cache, no-transform", page
        assert r.headers["content-encoding"] == "gzip" and "Accept-Encoding" in r.headers["vary"], page
        assert "</html>" in r.text and int(r.headers["content-length"]) < len(r.content) / 2, page
        plain = server.get(page, headers={"accept": "text/html", "accept-encoding": "identity"})
        assert "content-encoding" not in plain.headers and plain.text == r.text, page
    for other in ("/brand/logo/icon-192.png", "/brand/logo/helpme-buoy.svg", "/healthz"):
        r = server.get(other)
        assert "content-encoding" not in r.headers and "no-transform" not in r.headers.get("cache-control", ""), other
