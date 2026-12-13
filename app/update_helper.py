"""Ayudante que aplica una actualización de Messages AI con la app cerrada (Windows y macOS/Linux).

Solo usa la biblioteca estándar: se ejecuta como `MessagesAI.exe --apply-update plan.json`
(el exe nuevo) o como `python helper.py plan.json` (copia de este archivo fuera del código).

Pasos:
1. Espera a que la app termine (pid del plan).
2. Hace una copia de seguridad de la versión actual en data/backups (guarda las 2 últimas).
3. Instala la nueva: exe -> sustituye el ejecutable; zip -> extracción segura (rechaza rutas
   absolutas o con ".."), sin tocar data/, .env, .venv ni .git; si requirements.txt cambió,
   pip install. git -> el pull ya se hizo; solo reinstala dependencias si cambiaron.
4. Relanza la app y espera a que escriba data/update_health.json con la versión nueva.
5. Si algo falla o no arranca a tiempo: vuelve a la copia de seguridad, relanza la versión
   anterior y deja el resultado en data/update_status.json para avisar en el panel.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path, PurePosixPath

log = logging.getLogger("messagesai.update")
KEEP_OUT = {"data", ".env", ".venv", "venv", ".git", "__pycache__", "build", "dist"}


# --------------------------------------------------------------------------- procesos
def wait_pid(pid: int, timeout: float = 120.0) -> bool:
    """True si el proceso terminó antes del timeout."""
    if pid <= 0:
        return True
    if sys.platform == "win32":
        import ctypes

        SYNCHRONIZE = 0x00100000
        k32 = ctypes.windll.kernel32
        handle = k32.OpenProcess(SYNCHRONIZE, False, pid)
        if not handle:
            return True  # ya no existe
        try:
            return k32.WaitForSingleObject(handle, int(timeout * 1000)) == 0
        finally:
            k32.CloseHandle(handle)
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            os.kill(pid, 0)  # en POSIX la señal 0 solo comprueba que existe
        except ProcessLookupError:
            return True
        except PermissionError:
            pass
        time.sleep(0.5)
    return False


def kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
    else:
        try:
            os.killpg(proc.pid, 15)
        except OSError:
            proc.terminate()
    try:
        proc.wait(15)
    except subprocess.TimeoutExpired:
        proc.kill()


def launch(cmd: list[str], cwd: str) -> subprocess.Popen:
    env = {**os.environ, "MESSAGESAI_NO_BROWSER": "1"}  # el panel ya abierto se recarga solo
    kwargs: dict = {"cwd": cwd, "env": env}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NEW_CONSOLE
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(cmd, **kwargs)  # noqa: S603 - lista de argumentos, sin shell


def wait_health(data_dir: Path, version: str, proc: subprocess.Popen, timeout: float) -> bool:
    health = data_dir / "update_health.json"
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            d = json.loads(health.read_text(encoding="utf-8"))
            if not version or str(d.get("version")) == version:
                return True
        except (OSError, ValueError):
            pass
        if proc.poll() is not None:  # se cerró solo: ha fallado
            return False
        time.sleep(1)
    return False


# --------------------------------------------------------------------------- archivos
def retry(fn, tries: int = 30, delay: float = 1.0):
    """Windows puede tardar en soltar un exe recién cerrado."""
    for i in range(tries):
        try:
            return fn()
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(delay)


def safe_extract(zip_path: Path, dest: Path) -> None:
    """Extrae rechazando rutas absolutas, con unidad o con '..' (zip slip)."""
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            p = PurePosixPath(name)
            drive = bool(p.parts) and ":" in p.parts[0]  # C:/... en Windows
            if p.is_absolute() or drive or ".." in p.parts:
                raise ValueError(f"Ruta no permitida en el zip: {info.filename}")
        for info in zf.infolist():
            zf.extract(info, dest)


def zip_dir(src: Path, out: Path) -> None:
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, dirs, files in os.walk(src):
            rel_root = Path(root).relative_to(src)
            dirs[:] = [d for d in dirs if not (rel_root == Path(".") and d in KEEP_OUT) and d != "__pycache__"]
            for f in files:
                if rel_root == Path(".") and f in KEEP_OUT:
                    continue
                full = Path(root) / f
                zf.write(full, (rel_root / f).as_posix())


def install_tree(src: Path, app_dir: Path) -> None:
    """Sustituye el código de app_dir por el de src, sin tocar los datos del usuario."""
    for entry in src.iterdir():
        if entry.name in KEEP_OUT:
            continue
        dest = app_dir / entry.name
        if dest.is_dir():
            shutil.rmtree(dest)
        elif dest.exists():
            dest.unlink()
        if entry.is_dir():
            shutil.copytree(entry, dest)
        else:
            shutil.copy2(entry, dest)


def file_hash(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else ""


def pip_install(python: str, app_dir: Path, best_effort: bool = False) -> None:
    if best_effort:
        try:
            pip_install(python, app_dir)
        except (subprocess.SubprocessError, OSError) as exc:
            log.warning("pip install falló al volver atrás (se relanza igualmente): %s", exc)
        return
    subprocess.run([python, "-m", "pip", "install", "-q", "-r", str(app_dir / "requirements.txt")],
                   cwd=app_dir, check=True, capture_output=True, timeout=1800)


def prune(backups: Path, keep: int) -> None:
    items = sorted((p for p in backups.iterdir() if p.is_file()), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in items[keep:]:
        old.unlink(missing_ok=True)


# --------------------------------------------------------------------------- flujo
def apply(plan: dict) -> dict:
    kind = plan["kind"]
    app_dir, data_dir = Path(plan["app_dir"]), Path(plan["data_dir"])
    backups = data_dir / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    old_v, new_v = plan["old_version"], plan.get("new_version", "")
    python = plan.get("python") or sys.executable

    if not wait_pid(int(plan["pid"]), 120):
        return {"result": "failed", "error": "Messages AI no se cerró a tiempo; no se actualizó nada."}

    # 1) copia de seguridad
    if kind == "exe":
        target = Path(plan["target"])
        backup = backups / f"MessagesAI-v{old_v}.exe"
        shutil.copy2(target, backup)
    elif kind == "zip":
        backup = backups / f"app-v{old_v}.zip"
        zip_dir(app_dir, backup)
    else:
        backup = None
    prune(backups, int(plan.get("keep_backups", 2)))

    def rollback(reason: str) -> dict:
        log.error("Actualización fallida (%s): volviendo a v%s", reason, old_v)
        try:
            if kind == "exe":
                retry(lambda: shutil.copy2(backup, Path(plan["target"])))
            elif kind == "zip":
                with tempfile.TemporaryDirectory() as tmp:
                    safe_extract(backup, Path(tmp))
                    before = file_hash(app_dir / "requirements.txt")
                    install_tree(Path(tmp), app_dir)
                    if file_hash(app_dir / "requirements.txt") != before:
                        pip_install(python, app_dir, best_effort=True)
            elif kind == "git" and plan.get("old_sha"):
                subprocess.run(["git", "reset", "--keep", plan["old_sha"]], cwd=app_dir, check=True,
                               capture_output=True)
                if plan.get("requirements_changed"):
                    pip_install(python, app_dir, best_effort=True)
            launch(plan["relaunch"], str(app_dir))
        except Exception as exc:  # noqa: BLE001
            log.exception("La vuelta atrás también falló")
            return {"result": "failed", "error": f"La actualización falló y no se pudo volver atrás: {exc}. "
                    f"Copia de seguridad en {backup}"}
        return {"result": "rolled_back", "version": old_v,
                "error": f"La versión nueva no funcionó ({reason}). Se volvió a la v{old_v}."}

    # 2) instalar
    try:
        if kind == "exe":
            new = Path(plan["new"])
            retry(lambda: shutil.copy2(new, Path(plan["target"])))
        elif kind == "zip":
            before = file_hash(app_dir / "requirements.txt")
            with tempfile.TemporaryDirectory() as tmp:
                safe_extract(Path(plan["new"]), Path(tmp))
                install_tree(Path(tmp), app_dir)
            if file_hash(app_dir / "requirements.txt") != before:
                pip_install(python, app_dir)
        elif kind == "git" and plan.get("requirements_changed"):
            pip_install(python, app_dir)
    except Exception as exc:  # noqa: BLE001
        return rollback(f"no se pudo instalar: {type(exc).__name__}")

    # 3) relanzar y comprobar que arranca
    (data_dir / "update_health.json").unlink(missing_ok=True)
    proc = launch(plan["relaunch"], str(app_dir))
    if not wait_health(data_dir, new_v, proc, float(plan.get("health_timeout", 120))):
        kill_tree(proc)
        return rollback("no arrancó")
    return {"result": "ok", "version": new_v or "nueva", "from": old_v}


def main(argv: list[str]) -> int:
    plan_path = Path(argv[0])
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    data_dir = Path(plan["data_dir"])
    logging.basicConfig(filename=str(data_dir / "update.log"), level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    print("Messages AI: aplicando la actualización, no cierres esta ventana...")
    try:
        result = apply(plan)
    except Exception as exc:  # noqa: BLE001
        log.exception("Error inesperado al actualizar")
        result = {"result": "failed", "error": f"Error inesperado al actualizar: {type(exc).__name__}"}
    result["at"] = time.time()
    (data_dir / "update_status.json").write_text(json.dumps(result), encoding="utf-8")
    log.info("Resultado: %s", result)
    print("Listo." if result["result"] == "ok" else result.get("error", ""))
    return 0 if result["result"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
