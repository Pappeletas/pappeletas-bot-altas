"""Orquestación del alta: idempotente por referencia, reanudable por pasos y con reintentos.

Pasos (cada uno se marca en el estado local y no se repite si ya se hizo):
  cuenta -> perfil -> responsable -> licencia -> verificado -> email_cliente
"""
from __future__ import annotations

import logging
import re
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from . import passwords
from .api import ApiError, EmailYaExiste, PappeletasApi, Sesion
from .models import AltaEvento
from .notifier import (Notificador, email_acceso, email_alerta, email_posible_duplicado, email_recompra_cliente,
                       email_recompra_info)
from .state import EstadoAltas

log = logging.getLogger(__name__)


@dataclass
class Resultado:
    referencia: str
    estado: str                      # ok | recompra | parcial | error | dry_run
    collective_id: str | None = None
    pasos: dict = field(default_factory=dict)
    error: str | None = None
    plan: list[str] = field(default_factory=list)  # solo en dry-run

    def a_dict(self) -> dict:
        return {"referencia": self.referencia, "idempotency_key": f"alta:{self.referencia}",
                "estado": self.estado, "colectivo_id_plataforma": self.collective_id,
                "pasos": {p: True for p in self.pasos}, "error": self.error}


class ErrorPermanente(Exception):
    """No se reintenta (p. ej. falta la contraseña provisional para retomar)."""


class ColectivoExistente(Exception):
    """El email ya tiene cuenta: es una recompra, no un alta nueva."""

    def __init__(self, motivo: str, collective_id: str | None = None):
        super().__init__(motivo)
        self.collective_id = collective_id


def _sumar_meses(d: date, meses: int) -> date:
    y, m = divmod(d.month - 1 + meses, 12)
    dia = min(d.day, [31, 29 if (d.year + y) % 4 == 0 and ((d.year + y) % 100 or (d.year + y) % 400 == 0) else 28,
                      31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m])
    return date(d.year + y, m + 1, dia)


class AltaService:
    def __init__(self, api: PappeletasApi, estado: EstadoAltas, notificador: Notificador, *,
                 admin_email: str, admin_password: str, licencia_id: str = "", licencia_nombre: str = "Premium",
                 licencia_meses: int = 12, login_url: str, email_alertas: str,
                 max_intentos: int = 3, esperas: tuple[float, ...] = (60, 300, 900), dormir=time.sleep,
                 on_evento: Callable[[str, dict], None] | None = None):
        self.api = api
        self.estado = estado
        self.notif = notificador
        self.admin_email = admin_email
        self.admin_password = admin_password
        self.licencia_id = licencia_id
        self.licencia_nombre = licencia_nombre
        self.licencia_meses = licencia_meses
        self.login_url = login_url
        self.email_alertas = email_alertas
        self.max_intentos = max_intentos
        self.esperas = esperas
        self.dormir = dormir
        self.on_evento = on_evento
        self._admin: Sesion | None = None

    def _emitir(self, tipo: str, datos: dict) -> None:
        if not self.on_evento:
            return
        try:
            self.on_evento(tipo, datos)
        except Exception:  # noqa: BLE001 - un aviso nunca debe romper el alta
            log.warning("Error emitiendo evento %s", tipo)

    # -- API pública ----------------------------------------------------------
    def plan(self, ev: AltaEvento) -> Resultado:
        """Dry-run: valida y describe lo que haría, sin llamar a la plataforma ni enviar emails."""
        inicio = ev.fecha_pago
        fin = _sumar_meses(inicio, self.licencia_meses)
        previo = self.estado.obtener(ev.referencia)
        hechos = (previo or {}).get("pasos", {})
        pasos = [
            f"[{'hecho' if 'aviso_duplicado' in hechos else 'pendiente'}] GET /admin/collectives: si otro colectivo con otro email se llama igual, aviso «Posible duplicado» a {self.email_alertas} (el alta sigue)",
            f"[{'hecho' if 'cuenta' in hechos else 'pendiente'}] POST /auth/collective id={ev.collective_id} email={ev.email} name={ev.nombre_colectivo!r} commercialInformation=true (contraseña provisional generada, no se muestra)",
            f"[{'hecho' if 'perfil' in hechos else 'pendiente'}] PUT /collective/me phone={ev.telefono} contactEmail={ev.email} {ev.metodo_pago}=true",
            f"[{'hecho' if 'responsable' in hechos else 'pendiente'}] PUT /collective/me/legal-representative name={ev.responsable!r} email={ev.email} phone={ev.telefono}",
            f"[{'hecho' if 'licencia' in hechos else 'pendiente'}] PUT /admin/collectives/{ev.collective_id}/license tipo={self.licencia_nombre} startsAt={inicio} expiresAt={fin} clientCode={ev.codigo_comercial or ''}",
            f"[{'hecho' if 'verificado' in hechos else 'pendiente'}] GET /admin/collectives/{ev.collective_id} (comprobar nombre, email y licencia)",
            f"[{'hecho' if 'email_cliente' in hechos else 'pendiente'}] Email de acceso a {ev.email}",
        ]
        return Resultado(ev.referencia, "dry_run", ev.collective_id, dict(hechos), plan=pasos)

    def procesar(self, ev: AltaEvento) -> Resultado:
        """Ejecuta el alta con reintentos. Nunca lanza: devuelve siempre un Resultado."""
        previo = self.estado.obtener(ev.referencia)
        if previo and previo["estado"] in ("ok", "recompra"):
            log.info("Alta %s ya procesada (%s): no se repite", ev.referencia, previo["estado"])
            cid = previo["collective_id"]
            if previo["estado"] == "recompra" and cid == ev.collective_id:
                cid = None  # recompra sin id conocido del colectivo existente
            return Resultado(ev.referencia, previo["estado"], cid, previo["pasos"])
        if previo and previo["email"] != ev.email:
            return self._fallo_definitivo(ev, "error", "La referencia ya se usó con otro email", previo["pasos"])

        self._emitir("inicio", {
            "referencia": ev.referencia,
            "colectivo": ev.nombre_colectivo,
            "email": ev.email,
            "metodo_pago": ev.metodo_pago,
            "pasos_previos": list((previo or {}).get("pasos", {}).keys()),
        })

        # ¿Este email ya compró antes con otra referencia? Entonces es una recompra: no se crea nada.
        if not (previo or {}).get("pasos", {}).get("cuenta"):
            anterior = self.estado.alta_previa_por_email(ev.email, excluir=ev.referencia)
            if anterior:
                return self._recompra(ev, ColectivoExistente(
                    f"El email ya se dio de alta con la referencia {anterior['referencia']}", anterior["collective_id"]))

        ultimo_error = ""
        for intento in range(1, self.max_intentos + 1):
            self.estado.iniciar(ev.referencia, ev.collective_id, ev.email)
            try:
                self._ejecutar(ev)
                fila = self.estado.obtener(ev.referencia)
                self.estado.cerrar(ev.referencia, "ok")
                log.info("Alta %s completada (colectivo %s)", ev.referencia, ev.collective_id)
                return Resultado(ev.referencia, "ok", ev.collective_id, fila["pasos"])
            except ColectivoExistente as exc:
                return self._recompra(ev, exc)
            except ErrorPermanente as exc:
                fila = self.estado.obtener(ev.referencia) or {"pasos": {}}
                return self._fallo_definitivo(ev, "error", str(exc), fila["pasos"])
            except ApiError as exc:
                ultimo_error = str(exc)
                self.estado.registrar_error(ev.referencia, ultimo_error)
                self._admin = None  # el token puede haber caducado
                if not exc.reintentable:
                    break
            except Exception as exc:  # noqa: BLE001 - cualquier fallo inesperado se reintenta y se alerta
                ultimo_error = f"{type(exc).__name__}: {exc}"
                self.estado.registrar_error(ev.referencia, ultimo_error)
                log.exception("Error en el alta %s", ev.referencia)
            if intento < self.max_intentos:
                espera = self.esperas[min(intento - 1, len(self.esperas) - 1)]
                log.warning("Alta %s: intento %d fallido (%s). Reintento en %ss", ev.referencia, intento, ultimo_error, espera)
                self._emitir("reintento", {
                    "referencia": ev.referencia,
                    "colectivo": ev.nombre_colectivo,
                    "intento": intento,
                    "max_intentos": self.max_intentos,
                    "espera": int(espera),
                    "error": ultimo_error,
                })
                self.dormir(espera)

        fila = self.estado.obtener(ev.referencia) or {"pasos": {}}
        estado = "parcial" if "cuenta" in fila["pasos"] else "error"
        return self._fallo_definitivo(ev, estado, ultimo_error, fila["pasos"])

    # -- pasos ----------------------------------------------------------------
    def _sesion_admin(self) -> Sesion:
        if self._admin is None:
            self._admin = self.api.login(self.admin_email, self.admin_password)
        return self._admin

    def _ejecutar(self, ev: AltaEvento) -> None:
        ref = ev.referencia
        hechos = self.estado.obtener(ref)["pasos"]

        # 0. ¿Otro colectivo con el mismo nombre y otro email? Se avisa a info@, pero el alta sigue.
        if "cuenta" not in hechos and "aviso_duplicado" not in hechos:
            self._avisar_si_duplicado(ev)

        # 1. Cuenta
        if "cuenta" not in hechos:
            pwd = self.estado.leer_password(ref) or passwords.generar()
            self.estado.guardar_password(ref, pwd)  # cifrada, antes de llamar: si se corta, se retoma con la misma
            try:
                self.api.registrar_colectivo(ev.collective_id, ev.email, pwd, ev.nombre_colectivo)
            except EmailYaExiste:
                # ¿Es nuestro (un reintento tras crear la cuenta) o de otro colectivo?
                existente = self.api.obtener_colectivo_admin(self._sesion_admin(), ev.collective_id)
                if not existente or not _mismo_email(existente, ev.email):
                    # No es nuestro: el colectivo ya existía. No se toca su cuenta ni su contraseña.
                    raise ColectivoExistente(f"El email {ev.email} ya tiene una cuenta en la plataforma")
            self.estado.marcar_paso(ref, "cuenta")

        pwd = self.estado.leer_password(ref)
        necesita_colectivo = not {"perfil", "responsable"} <= set(self.estado.obtener(ref)["pasos"])
        sesion_col: Sesion | None = None
        if necesita_colectivo:
            if not pwd:
                raise ErrorPermanente("La cuenta existe pero no se conserva la contraseña provisional: completar a mano")
            sesion_col = self.api.login(ev.email, pwd)

        # 2. Información básica
        if "perfil" not in self.estado.obtener(ref)["pasos"]:
            actual = self.api.obtener_mi_colectivo(sesion_col)  # type: ignore[arg-type]
            self.api.actualizar_informacion_basica(
                sesion_col, actual, nombre=ev.nombre_colectivo, telefono=ev.telefono, email_publico=ev.email,  # type: ignore[arg-type]
                bizum=ev.metodo_pago == "bizum", paypal=ev.metodo_pago == "paypal")
            self.estado.marcar_paso(ref, "perfil")

        # 3. Responsable
        if "responsable" not in self.estado.obtener(ref)["pasos"]:
            self.api.actualizar_representante(sesion_col, ev.collective_id, ev.responsable, ev.email, ev.telefono)  # type: ignore[arg-type]
            self.estado.marcar_paso(ref, "responsable")

        # 4. Licencia (solo admin)
        admin = self._sesion_admin()
        inicio = ev.fecha_pago
        fin = _sumar_meses(inicio, self.licencia_meses)
        lic_id = self._licencia_id(admin)
        if "licencia" not in self.estado.obtener(ref)["pasos"]:
            actual = self.api.obtener_colectivo_admin(admin, ev.collective_id)
            self.api.actualizar_licencia(admin, ev.collective_id, inicio=inicio.isoformat(), fin=fin.isoformat(),
                                         licencia_id=lic_id, codigo_cliente=ev.codigo_comercial, actual=actual)
            self.estado.marcar_paso(ref, "licencia")

        # 5. Verificación
        if "verificado" not in self.estado.obtener(ref)["pasos"]:
            col = self.api.obtener_colectivo_admin(admin, ev.collective_id)
            problemas = _verificar(col, ev, lic_id)
            if problemas:
                raise ApiError(500, "Verificación fallida: " + "; ".join(problemas))
            self.estado.marcar_paso(ref, "verificado")

        # 6. Email de acceso (lo último: solo si todo lo anterior está bien)
        if "email_cliente" not in self.estado.obtener(ref)["pasos"]:
            if not pwd:
                raise ErrorPermanente("Sin contraseña provisional para el email de acceso: enviar acceso a mano")
            asunto, cuerpo = email_acceso(ev.nombre, ev.nombre_colectivo, ref, self.login_url, ev.email, pwd)
            self.notif.enviar(ev.email, asunto, cuerpo, responder_a=self.email_alertas)
            self.estado.marcar_paso(ref, "email_cliente")

    def _licencia_id(self, admin: Sesion) -> str:
        if self.licencia_id:
            return self.licencia_id
        for t in self.api.tipos_licencia(admin):
            if str(t.get("name", "")).strip().lower() == self.licencia_nombre.lower():
                self.licencia_id = str(t["identificator"])
                return self.licencia_id
        raise ApiError(500, f"No existe el tipo de licencia {self.licencia_nombre!r}")

    def _recompra(self, ev: AltaEvento, exc: ColectivoExistente) -> Resultado:
        """Registra la compra como recompra del colectivo existente y avisa a info@ y al cliente (sin contraseña)."""
        ref = ev.referencia
        if not exc.collective_id:
            exc.collective_id = self._buscar_id_por_email(ev.email)
        if not self.estado.obtener(ref):
            self.estado.iniciar(ref, exc.collective_id or ev.collective_id, ev.email)
        self.estado.cerrar(ref, "recompra", str(exc))  # borra cualquier contraseña provisional generada
        if exc.collective_id:
            self.estado.fijar_collective_id(ref, exc.collective_id)
        log.info("Alta %s es una recompra: %s", ref, exc)
        try:
            asunto, cuerpo = email_recompra_cliente(ev.nombre, ev.nombre_colectivo, ref, self.login_url, ev.email)
            self.notif.enviar(ev.email, asunto, cuerpo, responder_a=self.email_alertas)
        except Exception:  # noqa: BLE001
            log.exception("No se pudo enviar el email de recompra al cliente (%s)", ref)
        try:
            asunto, cuerpo = email_recompra_info(ref, ev.nombre_colectivo, ev.email, ev.metodo_pago,
                                                 str(exc), exc.collective_id)
            self.notif.enviar(self.email_alertas, asunto, cuerpo)
        except Exception:  # noqa: BLE001
            log.exception("No se pudo avisar a info@ de la recompra %s", ref)
        return Resultado(ref, "recompra", exc.collective_id, {}, str(exc))

    def _colectivos(self) -> list[dict]:
        return self.api.listar_colectivos_admin(self._sesion_admin())

    def _buscar_id_por_email(self, email: str) -> str | None:
        try:
            for c in self._colectivos():
                if str(c.get("email") or "").strip().lower() == email:
                    return str(c.get("id"))
        except Exception:  # noqa: BLE001 - solo es para dar el id a info@
            log.warning("No se pudo buscar el colectivo por email")
        return None

    def _avisar_si_duplicado(self, ev: AltaEvento) -> None:
        """Aviso a info@ si ya hay un colectivo que se llama igual con otro email. Nunca bloquea el alta."""
        clave = _normalizar_nombre(ev.nombre_colectivo)
        try:
            iguales = [c for c in self._colectivos()
                       if _normalizar_nombre(str(c.get("name") or "")) == clave
                       and str(c.get("email") or "").strip().lower() != ev.email
                       and str(c.get("id")) != ev.collective_id]
        except Exception as exc:  # noqa: BLE001
            log.warning("No se pudo comprobar si %r está duplicado: %s", ev.nombre_colectivo, exc)
            return
        if iguales:
            asunto, cuerpo = email_posible_duplicado(ev.referencia, ev.nombre_colectivo, ev.email, ev.collective_id, iguales)
            self.notif.enviar(self.email_alertas, asunto, cuerpo)
            log.warning("Alta %s: posible duplicado de %d colectivo(s)", ev.referencia, len(iguales))
        self.estado.marcar_paso(ev.referencia, "aviso_duplicado")

    def _fallo_definitivo(self, ev: AltaEvento, estado: str, error: str, pasos: dict | None = None) -> Resultado:
        pasos = pasos or {}
        if self.estado.obtener(ev.referencia):
            self.estado.cerrar(ev.referencia, estado, error)
        try:
            asunto, cuerpo = email_alerta(ev.referencia, ev.nombre_colectivo, ev.email, estado, error, pasos)
            self.notif.enviar(self.email_alertas, asunto, cuerpo)
        except Exception:  # noqa: BLE001
            log.exception("No se pudo enviar la alerta del alta %s", ev.referencia)
        log.error("Alta %s terminó en %s: %s", ev.referencia, estado, error)
        return Resultado(ev.referencia, estado, ev.collective_id if "cuenta" in pasos else None, pasos, error)


def _normalizar_nombre(nombre: str) -> str:
    """Sin tildes, mayúsculas, signos ni espacios: «C.D. Horizonte» == «cd  horizonte» == «CD-Horizonte»."""
    sin_tildes = "".join(ch for ch in unicodedata.normalize("NFKD", nombre) if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", "", sin_tildes.lower())


def _mismo_email(col: dict, email: str) -> bool:
    candidatos = [
        col.get("email"),
        (col.get("user") or {}).get("email"),
        col.get("contactEmail"),
        (col.get("collectiveLegalRepresentative") or {}).get("email"),
    ]
    return any(isinstance(c, str) and c.lower() == email for c in candidatos)


def _verificar(col: dict | None, ev: AltaEvento, lic_id: str) -> list[str]:
    if not col:
        return ["el colectivo no aparece en el panel de admin"]
    problemas = []
    if str(col.get("name", "")).strip() != ev.nombre_colectivo:
        problemas.append(f"nombre {col.get('name')!r}")
    if not _mismo_email(col, ev.email):
        problemas.append("email distinto")
    lic = col.get("collectiveLicense") or col.get("license") or {}
    tipo = (
        lic.get("licenseTypeIdentificator")
        or (lic.get("collectiveLicenseType") or {}).get("identificator")
        or (lic.get("type") or {}).get("identificator")
    )
    if tipo is not None and str(tipo) != str(lic_id):
        problemas.append(f"licencia {tipo!r}")
    return problemas
