"""Prepara los archivos de la Release en dist/:

- messages-ai-vX.Y.Z.zip : el código (archivos de git, static/ incluido), sin datos de usuario.
- <archivo>.sha256        : para MessagesAI.exe y el zip, formato `sha256sum` ("<hex>  <nombre>").

El actualizador de la app descarga el archivo y verifica su SHA-256 antes de instalar nada.
Uso: python -m scripts.package_release
"""
from __future__ import annotations

import hashlib
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
EXCLUDE_TOP = {"data", ".env", "dist", "build"}


def version() -> str:
    ns: dict = {}
    exec((ROOT / "app" / "version.py").read_text(encoding="utf-8"), ns)
    return ns["__version__"]


def write_sha256(path: Path) -> Path:
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    out = path.with_name(path.name + ".sha256")
    out.write_text(f"{digest}  {path.name}\n", encoding="utf-8", newline="\n")
    return out


def main() -> None:
    DIST.mkdir(exist_ok=True)
    files = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    zpath = DIST / f"messages-ai-v{version()}.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in files:
            if f.split("/")[0] in EXCLUDE_TOP or not (ROOT / f).is_file():
                continue
            zf.write(ROOT / f, f)
    for p in (zpath, DIST / "MessagesAI.exe"):
        if p.exists():
            print(f"{write_sha256(p).name}")
    print(f"Listo: {zpath.name}")


if __name__ == "__main__":
    main()
