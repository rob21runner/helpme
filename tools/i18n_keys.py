"""Relève les textes à traduire (le français sert de clé) et vérifie les fichiers de langue.

    python tools/i18n_keys.py                # textes manquants pour chaque langue, dashboard et agent
    python tools/i18n_keys.py --json web en  # squelette JSON des clés manquantes (web ou agent)

Sources : textes fixes des pages HTML, appels t("…") / tn(n, "…", "…") du JavaScript, messages d'erreur du
serveur, catalogue des réparations, résultats renvoyés par l'agent, et appels tr("…") du code Rust de l'agent.
"""
import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "server" / "app" / "web"
AGENT = ROOT / "agent"
LANGS = ["en", "es", "de", "it", "pt"]

STR = r'"((?:[^"\\]|\\.)*)"'
IGNORED = {"ABCD-1234", "Help Me", "Windows", "—", "WINWORD.EXE", "http://127.0.0.1:11434", "qwen2.5vl:7b", "https://discord.com/api/webhooks/…", "«", "»", "« ", " »"}


def unescape(s: str) -> str:
    return json.loads(f'"{s}"')


class _Html(HTMLParser):
    SKIP = {"script", "style", "svg"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.keys: set[str] = set()
        self.stack: list[tuple[str, bool]] = []

    def _skipping(self) -> bool:
        return any(tag in self.SKIP or no for tag, no in self.stack)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        void = tag in {"input", "img", "meta", "link", "br", "source", "use", "path", "circle"}
        skip = "data-no-i18n" in a
        if not (self._skipping() or skip):
            for name in ("aria-label", "placeholder", "title", "alt", "data-tpl"):
                if a.get(name):
                    self.keys.add(" ".join(a[name].split()))
        if not void:
            self.stack.append((tag, skip))

    def handle_endtag(self, tag):
        while self.stack:
            t, _ = self.stack.pop()
            if t == tag:
                break

    def handle_data(self, data):
        text = " ".join(data.split())
        if text and not self._skipping():
            self.keys.add(text)


def html_keys(path: Path) -> set[str]:
    p = _Html()
    p.feed(path.read_text(encoding="utf-8"))
    return p.keys


def js_keys(path: Path) -> set[str]:
    src = path.read_text(encoding="utf-8")
    keys = {unescape(m) for m in re.findall(r"\bt\(\s*" + STR, src)}
    for a, b in re.findall(r"\btn\([^\"]*?" + STR + r"\s*,\s*" + STR, src):
        keys |= {unescape(a), unescape(b)}
    # tables de textes traduits à l'affichage (t(TABLE[clé]))
    for name in ("ALERT_HELP", "END_TEXT", "RELAY_REFUSED", "ERROR_TEXT", "URGENCY", "TEXTS", "ERRORS"):
        m = re.search(r"const " + name + r" = \{(.*?)\n\};", src, re.S)
        if m:
            keys |= {unescape(v) for v in re.findall(r"^\s*\w+:\s*" + STR + r",?\s*(?://.*)?$", m.group(1), re.M)}
    return keys


def rust_keys(path: Path) -> set[str]:
    src = path.read_text(encoding="utf-8")
    keys = {unescape(m) for m in re.findall(r"\btr(?:_vars)?\(\s*" + STR, src)}
    keys |= {unescape(m) for m in re.findall(r"\bplain\(\s*" + STR, src)}
    keys |= {unescape(m) for m in re.findall(r"map_err\(\|_\| " + STR + r"\.to_string\(\)\)", src)}
    keys |= {unescape(m) for m in re.findall(STR + r"\.into\(\),\s*json!", src)}
    keys |= {unescape(m) for m in re.findall(r'"message":\s*' + STR, src)}
    keys |= {unescape(m) for m in re.findall(r"Err\(\s*" + STR + r"\.into\(\)\)", src)}
    return keys


def server_keys() -> set[str]:
    """Textes que le serveur renvoie et que le dashboard affiche (erreurs, catalogue, réglages)."""
    keys: set[str] = set()
    for f in (ROOT / "server" / "app").rglob("*.py"):
        src = f.read_text(encoding="utf-8")
        keys |= {unescape(m) for m in re.findall(r"HTTPException\(\s*status\.\w+,\s*" + STR, src)}
        keys |= {unescape(m) for m in re.findall(r"DiagnosisError\(\s*" + STR, src)}
        keys |= {unescape(m) for m in re.findall(r"^\s*error = " + STR, src, re.M)}
        keys |= {unescape(m) for m in re.findall(r"return \(?(?:True|False),\s*" + STR, src)}
        keys |= {unescape(m) for m in re.findall(r"raise ValueError\(\s*" + STR, src)}
    admin = (ROOT / "server" / "app" / "routes" / "admin.py").read_text(encoding="utf-8")
    keys |= {unescape(m) for m in re.findall(r'return "([^"]+)"', admin)}
    sec = (ROOT / "server" / "app" / "security.py").read_text(encoding="utf-8")
    keys |= {unescape(m) for m in re.findall(r"HTTPException\([^\n]*?" + STR, sec)}
    sys.path.insert(0, str(ROOT / "server"))
    from app.actions import CATALOG
    for c in CATALOG.values():
        keys |= {c["label"], c["when"]}
    return keys


def agent_result_keys() -> set[str]:
    src = AGENT / "src-tauri" / "src"
    return rust_keys(src / "repair.rs") | rust_keys(src / "elevated.rs")


def web_keys() -> set[str]:
    keys = html_keys(WEB / "index.html") | html_keys(WEB / "login.html")
    keys |= js_keys(WEB / "assets" / "app.js") | js_keys(WEB / "assets" / "touch.js") | js_keys(WEB / "assets" / "login.js") | js_keys(WEB / "assets" / "admin.js")
    keys |= server_keys() | agent_result_keys()
    return {k for k in keys if k.strip() and k not in IGNORED and re.search(r"[A-Za-zÀ-ÿ]", k)}


def agent_keys() -> set[str]:
    keys: set[str] = set()
    for f in (AGENT / "ui").glob("*.html"):
        keys |= html_keys(f)
    for f in (AGENT / "ui").glob("*.js"):
        keys |= js_keys(f)
    for f in (AGENT / "src-tauri" / "src").glob("*.rs"):
        keys |= {unescape(m) for m in re.findall(r"\btr(?:_vars)?\(\s*" + STR, f.read_text(encoding="utf-8"))}
    keys |= agent_result_keys()
    sys.path.insert(0, str(ROOT / "server"))
    from app.actions import CATALOG
    keys |= {"{helper} " + c["notice"] for c in CATALOG.values()}   # annonce : « {helper} ferme le programme {app} »
    return {k for k in keys if k.strip() and k not in IGNORED and re.search(r"[A-Za-zÀ-ÿ]", k)}


TARGETS = {
    "web": (web_keys, WEB / "assets" / "i18n"),
    "agent": (agent_keys, AGENT / "ui" / "i18n"),
}


def missing(target: str, lang: str) -> list[str]:
    collect, folder = TARGETS[target]
    path = folder / f"{lang}.json"
    have = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return sorted(k for k in collect() if not have.get(k))


def placeholders(s: str) -> set[str]:
    return set(re.findall(r"\{(\w+)\}", s))


def bad_placeholders(target: str, lang: str) -> list[str]:
    _, folder = TARGETS[target]
    path = folder / f"{lang}.json"
    have = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return sorted(k for k, v in have.items() if placeholders(k) != placeholders(v))


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--json":
        print(json.dumps({k: "" for k in missing(sys.argv[2], sys.argv[3])}, ensure_ascii=False, indent=1))
    elif len(sys.argv) == 3 and sys.argv[1] == "--keys":
        for k in sorted(TARGETS[sys.argv[2]][0]()):
            print(k)
    else:
        for target in TARGETS:
            for lang in LANGS:
                m = missing(target, lang)
                print(f"{target}/{lang}: {len(m)} manquant(s)")
