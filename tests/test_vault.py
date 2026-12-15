"""Cajón de claves de cada cuenta."""
from fastapi.testclient import TestClient

from app import main
from app.db import Database

H = {"X-KC": "1"}


def test_vault(settings, caplog):
    with TestClient(main.create_app(settings), base_url="http://localhost:8421") as c:
        db = Database(settings.db_path)
        a, b = db.upsert_account(1, "uno", b"x"), db.upsert_account(2, "dos", b"x")
        url = f"/api/accounts/{a}/vault"
        assert c.post(url, headers=H, json={"title": "vacía"}).status_code == 400
        i = c.post(url, headers=H, json={"title": "Kick", "user": "yo@ejemplo.com", "secret": " cláve 1 "}).json()["id"]
        listed = c.get(url)
        assert listed.json() == [{"id": i, "title": "Kick", "user": "yo@ejemplo.com", "note": "", "has_secret": True,
                                  "broken": False}]
        assert "cláve" not in listed.text and "cláve" not in c.get("/api/status").text

        reveal = f"{url}/{i}/reveal"
        assert c.post(reveal).status_code == 403                       # otra web no puede pedirla
        assert c.post(reveal, headers=H).json() == {"secret": " cláve 1 "}
        # editar sin escribir la clave la conserva; escribiéndola, la cambia
        c.put(f"{url}/{i}", headers=H, json={"title": "Kick 2", "user": "yo@ejemplo.com", "secret": None})
        assert c.post(reveal, headers=H).json()["secret"] == " cláve 1 "
        c.put(f"{url}/{i}", headers=H, json={"title": "Kick 2", "user": "yo@ejemplo.com", "secret": "nueva"})
        assert c.post(reveal, headers=H).json()["secret"] == "nueva"

        # cada cuenta solo ve lo suyo
        other = f"/api/accounts/{b}/vault"
        assert c.get(other).json() == []
        assert c.post(f"{other}/{i}/reveal", headers=H).status_code == 404
        assert c.delete(f"{other}/{i}", headers=H).status_code == 404

        # cifrado en disco y fuera del registro
        blob = db.vault_list(a)[0][1]
        assert b"nueva" not in blob and b"ejemplo" not in blob and "nueva" not in caplog.text
        assert c.delete(f"{url}/{i}", headers=H).json() == {"ok": True} and c.get(url).json() == []

        c.post(url, headers=H, json={"user": "x"})
        db.delete_account(a)
        assert db.vault_list(a) == []                                  # se borra con la cuenta
        db.close()
