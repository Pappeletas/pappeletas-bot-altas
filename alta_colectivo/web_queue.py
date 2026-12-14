"""Cola de tareas de la WEB Pappeletas (pull + informe de resultado, firmado con HMAC).

Contrato (spec §2 y §7). Mientras la WEB no tenga la cola, el bot funciona con el CLI
(`python -m alta_colectivo procesar evento.json`).

GET  {WEB_QUEUE_URL}/tareas?tipo=crear_colectivo&limite=5   -> [{"tarea_id": "...", "alta": {...}}]
POST {WEB_QUEUE_URL}/tareas/{tarea_id}/resultado            -> {"estado": "ok"|"recompra"|"parcial"|"error", ...}
Cabeceras: X-Timestamp (epoch s), X-Signature = hex(HMAC-SHA256(secret, f"{ts}.{metodo}.{ruta}.{body}"))
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from urllib.parse import urlparse

import requests


class ColaWeb:
    def __init__(self, base_url: str, secreto: str, timeout: float = 15.0):
        if not base_url or not secreto:
            raise RuntimeError("WEB_QUEUE_URL y WEB_QUEUE_SECRET son obligatorios para usar la cola")
        self.base = base_url.rstrip("/")
        self.secreto = secreto.encode()
        self.timeout = timeout

    def _firmar(self, metodo: str, url: str, body: str) -> dict:
        ts = str(int(time.time()))
        ruta = urlparse(url).path
        firma = hmac.new(self.secreto, f"{ts}.{metodo}.{ruta}.{body}".encode(), hashlib.sha256).hexdigest()
        return {"X-Timestamp": ts, "X-Signature": firma, "Content-Type": "application/json"}

    def pedir_tareas(self, limite: int = 5) -> list[dict]:
        url = f"{self.base}/tareas"
        r = requests.get(url, params={"tipo": "crear_colectivo", "limite": limite},
                         headers=self._firmar("GET", url, ""), timeout=self.timeout)
        r.raise_for_status()
        datos = r.json()
        return datos if isinstance(datos, list) else []

    def informar(self, tarea_id: str, resultado: dict) -> None:
        url = f"{self.base}/tareas/{tarea_id}/resultado"
        body = json.dumps(resultado, separators=(",", ":"), ensure_ascii=False)
        r = requests.post(url, data=body.encode(), headers=self._firmar("POST", url, body), timeout=self.timeout)
        r.raise_for_status()
