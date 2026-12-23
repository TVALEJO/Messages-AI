"""Persistencia en SQLite (stdlib). Tokens se guardan cifrados."""
from __future__ import annotations

import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .models import Account, SessionConfig

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kick_user_id INTEGER NOT NULL UNIQUE,
    username TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    token_blob BLOB NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS session_configs (
    account_id INTEGER PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
    config_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vault (       -- cajón de claves de cada cuenta (blob cifrado)
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    blob BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS message_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL,
    channel_slug TEXT NOT NULL,
    text TEXT NOT NULL,
    status TEXT NOT NULL,          -- sent | failed | rejected | skipped
    detail TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS usage_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL,
    kind TEXT NOT NULL,            -- vision | transcribe
    cost_usd REAL NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_msg_acc_time ON message_log(account_id, created_at);
CREATE INDEX IF NOT EXISTS ix_usage_acc_time ON usage_log(account_id, created_at);
"""


class Database:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.executescript(SCHEMA)
        # El registro de cada ciclo crece rápido: lo no enviado se guarda una semana
        self._conn.execute("DELETE FROM message_log WHERE status<>'sent' AND created_at<?", (time.time() - 7 * 86400,))
        self._conn.commit()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    # ---------- cuentas ----------
    def upsert_account(self, kick_user_id: int, username: str, token_blob: bytes) -> int:
        with self._tx() as c:
            row = c.execute("SELECT id FROM accounts WHERE kick_user_id=?", (kick_user_id,)).fetchone()
            if row:
                c.execute(
                    "UPDATE accounts SET username=?, token_blob=? WHERE id=?",
                    (username, token_blob, row["id"]),
                )
                return int(row["id"])
            cur = c.execute(
                "INSERT INTO accounts(kick_user_id, username, token_blob, created_at) VALUES(?,?,?,?)",
                (kick_user_id, username, token_blob, time.time()),
            )
            return int(cur.lastrowid)

    def list_accounts(self) -> list[Account]:
        with self._tx() as c:
            rows = c.execute("SELECT id, kick_user_id, username, label FROM accounts ORDER BY id").fetchall()
        return [Account(**dict(r)) for r in rows]

    def get_account(self, account_id: int) -> Account | None:
        with self._tx() as c:
            r = c.execute(
                "SELECT id, kick_user_id, username, label FROM accounts WHERE id=?", (account_id,)
            ).fetchone()
        return Account(**dict(r)) if r else None

    def set_label(self, account_id: int, label: str) -> None:
        with self._tx() as c:
            c.execute("UPDATE accounts SET label=? WHERE id=?", (label[:60], account_id))

    def delete_account(self, account_id: int) -> None:
        with self._tx() as c:
            c.execute("DELETE FROM accounts WHERE id=?", (account_id,))

    def get_token_blob(self, account_id: int) -> bytes | None:
        with self._tx() as c:
            r = c.execute("SELECT token_blob FROM accounts WHERE id=?", (account_id,)).fetchone()
        return bytes(r["token_blob"]) if r else None

    def set_token_blob(self, account_id: int, blob: bytes) -> None:
        with self._tx() as c:
            c.execute("UPDATE accounts SET token_blob=? WHERE id=?", (blob, account_id))

    # ---------- configuración de sesión ----------
    def get_config(self, account_id: int) -> SessionConfig:
        with self._tx() as c:
            r = c.execute("SELECT config_json FROM session_configs WHERE account_id=?", (account_id,)).fetchone()
        return SessionConfig.model_validate_json(r["config_json"]) if r else SessionConfig()

    def save_config(self, account_id: int, cfg: SessionConfig) -> None:
        with self._tx() as c:
            c.execute(
                "INSERT INTO session_configs(account_id, config_json) VALUES(?,?) "
                "ON CONFLICT(account_id) DO UPDATE SET config_json=excluded.config_json",
                (account_id, cfg.model_dump_json()),
            )

    # ---------- cajón de claves ----------
    def vault_list(self, account_id: int) -> list[tuple[int, bytes]]:
        with self._tx() as c:
            rows = c.execute("SELECT id, blob FROM vault WHERE account_id=? ORDER BY id", (account_id,)).fetchall()
        return [(int(r["id"]), bytes(r["blob"])) for r in rows]

    def vault_save(self, account_id: int, blob: bytes, item_id: int | None = None) -> int:
        with self._tx() as c:
            if item_id is None:
                return int(c.execute("INSERT INTO vault(account_id, blob) VALUES(?,?)", (account_id, blob)).lastrowid)
            c.execute("UPDATE vault SET blob=? WHERE id=? AND account_id=?", (blob, item_id, account_id))
            return item_id

    def vault_delete(self, account_id: int, item_id: int) -> bool:
        with self._tx() as c:
            return c.execute("DELETE FROM vault WHERE id=? AND account_id=?", (item_id, account_id)).rowcount > 0

    # ---------- logs ----------
    def log_message(self, account_id: int, slug: str, text: str, status: str, detail: str = "") -> None:
        with self._tx() as c:
            c.execute(
                "INSERT INTO message_log(account_id, channel_slug, text, status, detail, created_at) "
                "VALUES(?,?,?,?,?,?)",
                (account_id, slug, text, status, detail[:500], time.time()),
            )

    def recent_messages(self, account_id: int, limit: int = 30, status: str | None = None) -> list[dict[str, Any]]:
        with self._tx() as c:
            rows = c.execute(
                "SELECT channel_slug, text, status, detail, created_at FROM message_log "
                "WHERE account_id=? AND (? IS NULL OR status=?) ORDER BY id DESC LIMIT ?",
                (account_id, status, status, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def last_log_id(self, account_id: int) -> int:
        with self._tx() as c:
            r = c.execute("SELECT MAX(id) n FROM message_log WHERE account_id=?", (account_id,)).fetchone()
        return int(r["n"] or 0)

    def sent_count_since(self, account_id: int, since: float) -> int:
        with self._tx() as c:
            r = c.execute(
                "SELECT COUNT(*) n FROM message_log WHERE account_id=? AND status='sent' AND created_at>=?",
                (account_id, since),
            ).fetchone()
        return int(r["n"])

    def log_usage(self, account_id: int, kind: str, cost: float, tin: int = 0, tout: int = 0) -> None:
        with self._tx() as c:
            c.execute(
                "INSERT INTO usage_log(account_id, kind, cost_usd, input_tokens, output_tokens, created_at) "
                "VALUES(?,?,?,?,?,?)",
                (account_id, kind, cost, tin, tout, time.time()),
            )

    def cost_since(self, since: float, account_id: int | None = None) -> float:
        q = "SELECT COALESCE(SUM(cost_usd),0) s FROM usage_log WHERE created_at>=?"
        args: tuple[Any, ...] = (since,)
        if account_id is not None:
            q += " AND account_id=?"
            args += (account_id,)
        with self._tx() as c:
            r = c.execute(q, args).fetchone()
        return float(r["s"])

    def summary(self, account_id: int, since: float) -> dict[str, Any]:
        """Qué hizo la cuenta desde `since`: mensajes por estado, motivos más frecuentes y gasto."""
        with self._tx() as c:
            rows = c.execute("SELECT status, detail, COUNT(*) n FROM message_log WHERE account_id=? AND created_at>=? "
                             "GROUP BY status, detail", (account_id, since)).fetchall()
        counts: dict[str, int] = {}
        reasons: dict[str, int] = {}
        for r in rows:
            counts[r["status"]] = counts.get(r["status"], 0) + r["n"]
            if r["status"] not in ("sent", "pending") and r["detail"]:
                why = re.split(r"[;(]|: comenta", re.sub(r"^\w+Error: ", "", r["detail"]))[0].strip()[:90]  # sin horas ni cifras que cambian
                reasons[why] = reasons.get(why, 0) + r["n"]
        top = sorted(reasons.items(), key=lambda x: -x[1])[:6]
        return {"counts": counts, "reasons": [{"text": t, "n": n} for t, n in top],
                "cost": round(self.cost_since(since, account_id), 4)}

    def close(self) -> None:
        with self._lock:
            self._conn.close()
