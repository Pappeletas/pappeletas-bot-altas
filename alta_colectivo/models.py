"""Modelo del evento de pago confirmado y normalización/validación de datos mínimos."""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import date

# Namespace fijo: el id del colectivo se deriva de la referencia del alta (uuid5),
# así un reintento siempre usa el mismo id y nunca crea un segundo colectivo.
NAMESPACE_ALTAS = uuid.UUID("7d3f8f0e-5b1a-4c55-9d7e-2a6c1f0b9e41")

EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")
MOVIL_RE = re.compile(r"^[67]\d{8}$")
METODOS = {"paypal", "bizum"}


class DatosInvalidos(ValueError):
    """Error de validación: no tiene sentido reintentar, hay que corregir los datos."""


def _limpiar(texto: str | None) -> str:
    return re.sub(r"\s+", " ", (texto or "")).strip()


def normalizar_movil(telefono: str) -> str:
    """Devuelve +34XXXXXXXXX o lanza DatosInvalidos si no es un móvil español."""
    digitos = re.sub(r"[^\d]", "", telefono or "")
    if digitos.startswith("0034"):
        digitos = digitos[4:]
    elif digitos.startswith("34") and len(digitos) == 11:
        digitos = digitos[2:]
    if not MOVIL_RE.match(digitos):
        raise DatosInvalidos(f"Teléfono móvil no válido: {telefono!r}")
    return f"+34{digitos}"


@dataclass(frozen=True)
class AltaEvento:
    """Pago confirmado de /alta (PayPal automático o Bizum tras «He recibido el Bizum»)."""

    referencia: str            # p. ej. PAP-7K2Q9X; clave de idempotencia
    metodo_pago: str           # paypal | bizum
    nombre_colectivo: str
    nombre: str                # nombre de quien paga
    apellidos: str
    email: str
    telefono: str
    importe: float | None = None
    pago_id: str | None = None  # paypal_capture_id, si existe
    codigo_comercial: str | None = None
    fecha_pago: date = field(default_factory=date.today)

    @classmethod
    def desde_dict(cls, d: dict) -> "AltaEvento":
        """Construye y valida el evento. Lanza DatosInvalidos con el primer problema."""
        try:
            ev = cls(
                referencia=_limpiar(d.get("referencia")).upper(),
                metodo_pago=_limpiar(d.get("metodo_pago")).lower(),
                nombre_colectivo=_limpiar(d.get("nombre_colectivo") or d.get("entidad")),
                nombre=_limpiar(d.get("nombre")),
                apellidos=_limpiar(d.get("apellidos")),
                email=_limpiar(d.get("email")).lower(),
                telefono=normalizar_movil(str(d.get("telefono") or "")),
                importe=float(d["importe"]) if d.get("importe") is not None else None,
                pago_id=_limpiar(d.get("pago_id") or d.get("paypal_capture_id")) or None,
                codigo_comercial=_limpiar(d.get("codigo_comercial")) or None,
                fecha_pago=date.fromisoformat(str(d["fecha_pago"])[:10]) if d.get("fecha_pago") else date.today(),
            )
        except (TypeError, ValueError) as exc:
            if isinstance(exc, DatosInvalidos):
                raise
            raise DatosInvalidos(str(exc)) from exc
        ev.validar()
        return ev

    def validar(self) -> None:
        if not re.fullmatch(r"[A-Z0-9\-]{4,40}", self.referencia):
            raise DatosInvalidos("Referencia de alta no válida")
        if self.metodo_pago not in METODOS:
            raise DatosInvalidos(f"Método de pago no válido: {self.metodo_pago!r}")
        if not 2 <= len(self.nombre_colectivo) <= 120:
            raise DatosInvalidos("Nombre del colectivo: entre 2 y 120 caracteres")
        if not 2 <= len(self.nombre) <= 60:
            raise DatosInvalidos("Nombre: entre 2 y 60 caracteres")
        if not 2 <= len(self.apellidos) <= 80:
            raise DatosInvalidos("Apellidos: entre 2 y 80 caracteres")
        if not EMAIL_RE.match(self.email) or len(self.email) > 255:
            raise DatosInvalidos("Email no válido")

    @property
    def collective_id(self) -> str:
        # Derivado de uuid5 (determinista por referencia), con bits de versión=4
        # porque api.pappeletas.com valida estrictamente UUIDv4.
        b = bytearray(uuid.uuid5(NAMESPACE_ALTAS, self.referencia).bytes)
        b[6] = (b[6] & 0x0F) | 0x40
        b[8] = (b[8] & 0x3F) | 0x80
        return str(uuid.UUID(bytes=bytes(b)))

    @property
    def responsable(self) -> str:
        return f"{self.nombre} {self.apellidos}"
