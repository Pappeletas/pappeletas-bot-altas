"""Contraseña provisional: aleatoria, cumple la política de la plataforma
(≥ 8 caracteres, al menos una mayúscula y un número)."""
from __future__ import annotations

import secrets
import string

# Sin caracteres ambiguos (0/O, 1/l/I) para que se pueda teclear desde el email.
_MAY = "ABCDEFGHJKLMNPQRSTUVWXYZ"
_MIN = "abcdefghijkmnopqrstuvwxyz"
_NUM = "23456789"
_SIM = "#$%*+-?"


def generar(longitud: int = 14) -> str:
    if longitud < 10:
        raise ValueError("longitud mínima 10")
    obligatorios = [secrets.choice(_MAY), secrets.choice(_MIN), secrets.choice(_NUM), secrets.choice(_SIM)]
    todos = _MAY + _MIN + _NUM + _SIM
    resto = [secrets.choice(todos) for _ in range(longitud - len(obligatorios))]
    chars = obligatorios + resto
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def cumple_politica(pwd: str) -> bool:
    return (len(pwd) >= 8 and any(c in string.ascii_uppercase for c in pwd)
            and any(c.isdigit() for c in pwd))
