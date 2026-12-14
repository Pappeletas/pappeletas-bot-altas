"""Cliente de api.pappeletas.com con las MISMAS llamadas que usa la web app.pappeletas.com.

Rutas y payloads sacados del JS público de la web (30-nov-2026). Si la plataforma cambia,
este es el único fichero que hay que tocar.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import requests

log = logging.getLogger(__name__)

ERR_EMAIL_EXISTE = "pappeletas.user.email_already_exists"
ERR_CREDENCIALES = "api.auth.login.invalid_credentials"


class ApiError(Exception):
    def __init__(self, status: int, mensaje: str, cuerpo: object = None):
        super().__init__(f"HTTP {status}: {mensaje}")
        self.status = status
        self.mensaje = mensaje
        self.cuerpo = cuerpo

    @property
    def reintentable(self) -> bool:
        # 5xx, 429 y errores de red se reintentan; 4xx de negocio, no.
        return self.status == 0 or self.status == 429 or self.status >= 500


class EmailYaExiste(ApiError):
    pass


@dataclass
class Sesion:
    token: str
    refresh_token: str | None = None


class PappeletasApi:
    def __init__(self, base_url: str, timeout: float = 20.0, session: requests.Session | None = None):
        self.base = base_url.rstrip("/")
        self.timeout = timeout
        self.http = session or requests.Session()
        self.http.headers.update({"Accept": "application/json", "User-Agent": "pappeletas-bot-altas/1.0"})

    # -- bajo nivel ---------------------------------------------------------
    def _req(self, metodo: str, ruta: str, *, json: dict | None = None, sesion: Sesion | None = None) -> object:
        headers = {"Authorization": f"Bearer {sesion.token}"} if sesion else {}
        try:
            r = self.http.request(metodo, f"{self.base}{ruta}", json=json, headers=headers, timeout=self.timeout)
        except requests.RequestException as exc:
            raise ApiError(0, f"Error de red: {exc}") from exc
        cuerpo: object
        try:
            cuerpo = r.json() if r.content else None
        except ValueError:
            cuerpo = r.text
        if r.status_code >= 400:
            if isinstance(cuerpo, dict):
                mensaje = cuerpo.get("message") or str(cuerpo)[:300]
            else:
                mensaje = str(cuerpo)[:300]
            if mensaje == ERR_EMAIL_EXISTE:
                raise EmailYaExiste(r.status_code, mensaje, cuerpo)
            raise ApiError(r.status_code, mensaje, cuerpo)
        return cuerpo

    # -- auth ---------------------------------------------------------------
    def login(self, email: str, password: str) -> Sesion:
        cuerpo = self._req("POST", "/auth/login", json={
            "email": email, "password": password,
        })
        if not isinstance(cuerpo, dict) or not cuerpo.get("token"):
            raise ApiError(200, "Login sin token en la respuesta", cuerpo)
        return Sesion(token=cuerpo["token"], refresh_token=cuerpo.get("refreshToken"))

    def registrar_colectivo(self, collective_id: str, email: str, password: str, nombre: str,
                            acepta_patrocinio: bool = True) -> None:
        """POST /auth/collective. La web no envía reCAPTCHA en esta llamada."""
        self._req("POST", "/auth/collective", json={
            "id": collective_id, "email": email, "password": password,
            "name": nombre, "commercialInformation": acepta_patrocinio,
        })

    # -- colectivo (sesión del propio colectivo) ----------------------------
    def obtener_mi_colectivo(self, s: Sesion) -> dict:
        cuerpo = self._req("GET", "/collective/me", sesion=s)
        return cuerpo if isinstance(cuerpo, dict) else {}

    def actualizar_informacion_basica(self, s: Sesion, actual: dict, *, nombre: str, telefono: str,
                                      email_publico: str, bizum: bool, paypal: bool) -> None:
        """PUT /collective/me. La web siempre manda todos los campos, así que partimos de lo actual."""
        def v(clave: str, defecto: object = "") -> object:
            valor = actual.get(clave)
            return defecto if valor is None else valor

        self._req("PUT", "/collective/me", sesion=s, json={
            "name": nombre,
            "description": v("description"),
            "address": v("address"),
            "bizum": bool(v("bizum", False)) or bizum,
            "visa": bool(v("visa", False)),
            "paypal": bool(v("paypal", False)) or paypal,
            "transfer": bool(v("transfer", False)),
            "cash": bool(v("cash", False)),
            "phone": telefono,
            "contactEmail": email_publico,
            "web": v("web"), "facebook": v("facebook"), "twitter": v("twitter"),
            "instagram": v("instagram"), "linkedin": v("linkedin"),
            "header": v("header", None), "logo": v("logo", None),
        })

    def actualizar_representante(self, s: Sesion, collective_id: str, nombre: str, email: str, telefono: str) -> None:
        """PUT /collective/me/legal-representative (sección «Responsables»)."""
        self._req("PUT", "/collective/me/legal-representative", sesion=s, json={
            "id": collective_id, "name": nombre, "email": email, "phone": telefono,
        })

    # -- admin ---------------------------------------------------------------
    def tipos_licencia(self, s: Sesion) -> list[dict]:
        cuerpo = self._req("GET", "/collective-license-types", sesion=s)
        return cuerpo if isinstance(cuerpo, list) else []

    def listar_colectivos_admin(self, s: Sesion, max_paginas: int = 200) -> list[dict]:
        """GET /admin/collectives paginado (la API ignora los filtros, así que se recorre entero)."""
        todos: list[dict] = []
        for pagina in range(1, max_paginas + 1):
            cuerpo = self._req("GET", f"/admin/collectives?page={pagina}", sesion=s)
            if not isinstance(cuerpo, dict):
                break
            lote = cuerpo.get("collection") or []
            todos.extend(c for c in lote if isinstance(c, dict))
            if not lote or len(todos) >= int(cuerpo.get("total_items") or 0):
                break
        return todos

    def obtener_colectivo_admin(self, s: Sesion, collective_id: str) -> dict | None:
        try:
            cuerpo = self._req("GET", f"/admin/collectives/{collective_id}", sesion=s)
        except ApiError as exc:
            if exc.status == 404:
                return None
            raise
        return cuerpo if isinstance(cuerpo, dict) else None

    def actualizar_licencia(self, s: Sesion, collective_id: str, *, inicio: str, fin: str,
                            licencia_id: str, codigo_cliente: str | None,
                            actual: dict | None = None) -> None:
        """PUT /admin/collectives/:id/license. Conserva lo que ya hubiera (adUrl, patrocinio…)."""
        lic = (actual or {}).get("collectiveLicense") or (actual or {}).get("license") or {}
        mgmt = lic.get("management") or {}
        self._req("PUT", f"/admin/collectives/{collective_id}/license", sesion=s, json={
            "id": lic.get("id") or collective_id,
            "startsAt": inicio,
            "expiresAt": fin,
            "description": lic.get("description") or "Alta automática tras pago",
            "isSponsored": bool(mgmt.get("isSponsored", lic.get("isSponsored", False))),
            "clientCode": codigo_cliente or mgmt.get("clientCode") or lic.get("clientCode") or "",
            "adUrl": mgmt.get("adUrl") or lic.get("adUrl") or "",
            "activityCode": mgmt.get("activityCode") or lic.get("activityCode") or "",
            "licenseTypeIdentificator": licencia_id,
        })
