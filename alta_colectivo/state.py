"""Estado local de cada alta (SQLite), para idempotencia y para retomar un alta a medias.

La contraseña provisional solo se guarda CIFRADA (Fernet) mientras el alta no ha terminado,
porque hace falta para entrar como el colectivo si se retoma. Al terminar (ok o fallo
definitivo) se borra.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone

from cryptography.fernet import Fernet

PASOS = ("aviso_duplicado", "cuenta", "perfil", "responsable", "licencia", "verificado", "email_cliente")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS altas (
  referencia     TEXT PRIMARY KEY,
  collective_id  TEXT NOT NULL,
  email          TEXT NOT NULL,
  estado         TEXT NOT NULL,           -- en_curso | ok | recompra | parcial | error | datos_invalidos
  pasos          TEXT NOT NULL DEFAULT '{}',
  intentos       INTEGER NOT NULL DEFAULT 0,
  pwd_cifrada    BLOB,
  ultimo_error   TEXT,
  creado_at      TEXT NOT NULL,
  actualizado_at TEXT NOT NULL
);
"""


def _ahora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class EstadoAltas:
    def __init__(self, path: str, clave_fernet: str):
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute(_SCHEMA)
        self._fernet = Fernet(clave_fernet.encode())
        self._lock = threading.Lock()

    def obtener(self, referencia: str) -> dict | None:
        row = self._db.execute("SELECT * FROM altas WHERE referencia=?", (referencia,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["pasos"] = json.loads(d["pasos"])
        return d

    def iniciar(self, referencia: str, collective_id: str, email: str) -> dict:
        """Crea la fila si no existe y suma un intento. Devuelve el estado actual."""
        with self._lock:
            self._db.execute(
                "INSERT INTO altas(referencia, collective_id, email, estado, creado_at, actualizado_at) "
                "VALUES(?,?,?,'en_curso',?,?) ON CONFLICT(referencia) DO NOTHING",
                (referencia, collective_id, email, _ahora(), _ahora()),
            )
            self._db.execute(
                "UPDATE altas SET intentos=intentos+1, actualizado_at=? WHERE referencia=?",
                (_ahora(), referencia),
            )
        return self.obtener(referencia)  # type: ignore[return-value]

    def marcar_paso(self, referencia: str, paso: str) -> None:
        assert paso in PASOS
        with self._lock:
            fila = self.obtener(referencia)
            pasos = fila["pasos"] if fila else {}
            pasos[paso] = _ahora()
            self._db.execute("UPDATE altas SET pasos=?, actualizado_at=? WHERE referencia=?",
                             (json.dumps(pasos), _ahora(), referencia))

    def guardar_password(self, referencia: str, pwd: str) -> None:
        self._db.execute("UPDATE altas SET pwd_cifrada=? WHERE referencia=?",
                         (self._fernet.encrypt(pwd.encode()), referencia))

    def leer_password(self, referencia: str) -> str | None:
        row = self._db.execute("SELECT pwd_cifrada FROM altas WHERE referencia=?", (referencia,)).fetchone()
        if not row or not row["pwd_cifrada"]:
            return None
        return self._fernet.decrypt(row["pwd_cifrada"]).decode()

    def cerrar(self, referencia: str, estado: str, error: str | None = None) -> None:
        """Estado final: borra siempre la contraseña cifrada."""
        self._db.execute(
            "UPDATE altas SET estado=?, ultimo_error=?, pwd_cifrada=NULL, actualizado_at=? WHERE referencia=?",
            (estado, error, _ahora(), referencia),
        )

    def alta_previa_por_email(self, email: str, excluir: str) -> dict | None:
        """Alta anterior (con otra referencia) del mismo email que llegó a crear la cuenta."""
        rows = self._db.execute(
            "SELECT * FROM altas WHERE lower(email)=lower(?) AND referencia<>? ORDER BY creado_at", (email, excluir),
        ).fetchall()
        for row in rows:
            d = dict(row)
            d["pasos"] = json.loads(d["pasos"])
            if d["estado"] == "ok" or "cuenta" in d["pasos"]:
                return d
        return None

    def fijar_collective_id(self, referencia: str, collective_id: str) -> None:
        self._db.execute("UPDATE altas SET collective_id=?, actualizado_at=? WHERE referencia=?",
                         (collective_id, _ahora(), referencia))

    def registrar_error(self, referencia: str, error: str) -> None:
        self._db.execute("UPDATE altas SET ultimo_error=?, actualizado_at=? WHERE referencia=?",
                         (error[:1000], _ahora(), referencia))

    def ultimas(self, limite: int = 10) -> list[dict]:
        rows = self._db.execute(
            "SELECT referencia, collective_id, email, estado, pasos, intentos, ultimo_error, creado_at, actualizado_at "
            "FROM altas ORDER BY actualizado_at DESC LIMIT ?",
            (limite,),
        ).fetchall()
        res = []
        for row in rows:
            d = dict(row)
            d["pasos"] = json.loads(d["pasos"])
            res.append(d)
        return res
