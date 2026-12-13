"""Login con Google (app de escritorio, OAuth 2.0 + PKCE) y la carpeta privada de la app en Drive.

Según la documentación oficial (revisada en diciembre de 2026):
- https://developers.google.com/identity/protocols/oauth2/native-app
  Cliente "Desktop app": cliente público, PKCE S256, redirección loopback (127.0.0.1).
  Google dice que en apps de escritorio el client_secret no es confidencial.
- https://developers.google.com/workspace/drive/api/guides/appdata
  Scope `drive.appdata` (no sensible): carpeta oculta que solo esta app puede leer.
- https://developers.google.com/workspace/drive/api/guides/manage-uploads
"""
from __future__ import annotations

import json
import time
import uuid
from urllib.parse import urlencode

import httpx

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
DRIVE_FILES = "https://www.googleapis.com/drive/v3/files"
DRIVE_UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
SCOPES = "openid email profile https://www.googleapis.com/auth/drive.appdata"
SYNC_FILE = "messages-ai-sync.json"


class GoogleError(RuntimeError):
    pass


def authorize_url(client_id: str, redirect_uri: str, state: str, challenge: str) -> str:
    return AUTH_URL + "?" + urlencode({
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPES,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
        "access_type": "offline",
        "prompt": "consent",  # garantiza un refresh token nuevo
    })


def _token(data: dict, old_refresh: str = "") -> dict:
    if "access_token" not in data:
        raise GoogleError(f"Respuesta de token inesperada: {data.get('error', list(data))}")
    return {
        "access_token": data["access_token"],
        "refresh_token": data.get("refresh_token") or old_refresh,
        "expires_at": time.time() + int(data.get("expires_in", 3600)),
    }


async def _post_token(http: httpx.AsyncClient, form: dict) -> dict:
    r = await http.post(TOKEN_URL, data={k: v for k, v in form.items() if v}, timeout=20)
    try:
        data = r.json()
    except ValueError:
        data = {}
    if r.status_code != 200:
        raise GoogleError(f"Google {r.status_code}: {data.get('error_description') or data.get('error') or r.text[:200]}")
    return data


async def exchange_code(http, client_id, client_secret, redirect_uri, code, verifier) -> dict:
    return _token(await _post_token(http, {
        "client_id": client_id, "client_secret": client_secret, "code": code,
        "code_verifier": verifier, "grant_type": "authorization_code", "redirect_uri": redirect_uri,
    }))


async def refresh(http, client_id, client_secret, refresh_token: str) -> dict:
    if not refresh_token:
        raise GoogleError("Sin refresh token: vuelve a entrar con Google")
    return _token(await _post_token(http, {
        "client_id": client_id, "client_secret": client_secret,
        "grant_type": "refresh_token", "refresh_token": refresh_token,
    }), refresh_token)


async def revoke(http: httpx.AsyncClient, token: str) -> None:
    await http.post(REVOKE_URL, data={"token": token}, timeout=15)


async def userinfo(http: httpx.AsyncClient, access_token: str) -> dict:
    r = await http.get(USERINFO_URL, headers={"Authorization": f"Bearer {access_token}"}, timeout=15)
    if r.status_code != 200:
        raise GoogleError(f"userinfo {r.status_code}")
    return r.json()


# ---------------------------------------------------------------- Drive (appDataFolder)
def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _check(r: httpx.Response, what: str) -> None:
    if r.status_code >= 400:
        raise GoogleError(f"Drive {what}: {r.status_code} {r.text[:200]}")


async def find_sync_file(http: httpx.AsyncClient, token: str) -> dict | None:
    """Busca el archivo de sincronización en appDataFolder ({id, modifiedTime} o None)."""
    r = await http.get(DRIVE_FILES, headers=_auth(token), timeout=20, params={
        "spaces": "appDataFolder", "fields": "files(id,name,modifiedTime)", "pageSize": 100})
    _check(r, "list")
    files = [f for f in r.json().get("files", []) if f.get("name") == SYNC_FILE]
    files.sort(key=lambda f: f.get("modifiedTime", ""), reverse=True)
    return files[0] if files else None


async def download(http: httpx.AsyncClient, token: str, file_id: str) -> dict:
    r = await http.get(f"{DRIVE_FILES}/{file_id}", headers=_auth(token), params={"alt": "media"}, timeout=30)
    _check(r, "download")
    return r.json()


async def upload(http: httpx.AsyncClient, token: str, data: dict, file_id: str | None) -> dict:
    """Crea (multipart, parents=appDataFolder) o actualiza (PATCH uploadType=media) el archivo."""
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    params = {"fields": "id,modifiedTime"}
    if file_id:
        r = await http.patch(f"{DRIVE_UPLOAD}/{file_id}", params={**params, "uploadType": "media"},
                             headers={**_auth(token), "Content-Type": "application/json"},
                             content=body, timeout=30)
    else:
        boundary = uuid.uuid4().hex
        meta = json.dumps({"name": SYNC_FILE, "parents": ["appDataFolder"], "mimeType": "application/json"})
        multipart = (
            f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{meta}\r\n"
            f"--{boundary}\r\nContent-Type: application/json\r\n\r\n"
        ).encode() + body + f"\r\n--{boundary}--\r\n".encode()
        r = await http.post(DRIVE_UPLOAD, params={**params, "uploadType": "multipart"},
                            headers={**_auth(token), "Content-Type": f"multipart/related; boundary={boundary}"},
                            content=multipart, timeout=30)
    _check(r, "upload")
    return r.json()
