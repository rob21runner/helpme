"""Empreinte du code réellement en service, affichée par /healthz.

Le numéro de commit ne prouve que l'état du dossier sur le serveur, pas ce que contient l'image Docker lancée. Cette
empreinte est calculée sur les fichiers chargés : la comparer à celle d'une révision Git, extraite à part
(git -c core.autocrlf=false archive <commit> server/app | tar x), avec : python server/app/version.py <dossier>/server/app
"""
import hashlib
import sys
from functools import lru_cache
from pathlib import Path


@lru_cache
def build_id(root: Path = Path(__file__).parent) -> str:
    total = hashlib.sha256()
    files = {p.relative_to(root).as_posix(): p for p in root.rglob("*")
             if p.is_file() and "__pycache__" not in p.parts}
    for name in sorted(files):
        total.update(f"{name}\0{hashlib.sha256(files[name].read_bytes()).hexdigest()}\n".encode())
    return total.hexdigest()[:12]


if __name__ == "__main__":
    print(build_id(Path(sys.argv[1]).resolve()) if len(sys.argv) > 1 else build_id())
