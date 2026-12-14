"""Configuración por variables de entorno. Nada de secretos en el código."""
from __future__ import annotations

import os
from dataclasses import dataclass


def _req(nombre: str) -> str:
    valor = os.environ.get(nombre, "").strip()
    if not valor:
        raise RuntimeError(f"Falta la variable de entorno {nombre}")
    return valor


@dataclass(frozen=True)
class Config:
    api_base_url: str
    admin_email: str
    admin_password: str
    state_db_path: str
    state_key: str                 # clave Fernet para cifrar la contraseña provisional mientras el alta está a medias
    licencia_identificador: str    # identificator de Premium en /collective-license-types ("" = buscar por nombre)
    licencia_nombre: str
    licencia_meses: int
    app_login_url: str
    mandrill_api_key: str
    email_remitente: str
    email_alertas: str
    web_queue_url: str             # "" = sin cola de la WEB (modo CLI)
    web_queue_secret: str
    max_intentos: int
    dry_run: bool
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    @classmethod
    def desde_entorno(cls, dry_run: bool | None = None) -> "Config":
        dry = os.environ.get("ALTA_DRY_RUN", "1") != "0" if dry_run is None else dry_run
        return cls(
            api_base_url=os.environ.get("PAPPELETAS_API_URL", "https://api.pappeletas.com").rstrip("/"),
            admin_email=_req("PAPPELETAS_ADMIN_EMAIL"),
            admin_password=_req("PAPPELETAS_ADMIN_PASSWORD"),
            state_db_path=os.environ.get("ALTA_STATE_DB", "altas_estado.sqlite3"),
            state_key=_req("ALTA_STATE_KEY"),
            licencia_identificador=os.environ.get("ALTA_LICENCIA_ID", ""),
            licencia_nombre=os.environ.get("ALTA_LICENCIA_NOMBRE", "Premium"),
            licencia_meses=int(os.environ.get("ALTA_LICENCIA_MESES", "12")),
            app_login_url=os.environ.get("APP_LOGIN_URL", "https://app.pappeletas.com/login"),
            mandrill_api_key=os.environ.get("MANDRILL_API_KEY", ""),
            email_remitente=os.environ.get("ALTA_EMAIL_REMITENTE", "info@pappeletas.com"),
            email_alertas=os.environ.get("ALTA_EMAIL_ALERTAS", "info@pappeletas.com"),
            web_queue_url=os.environ.get("WEB_QUEUE_URL", "").rstrip("/"),
            web_queue_secret=os.environ.get("WEB_QUEUE_SECRET", ""),
            max_intentos=int(os.environ.get("ALTA_MAX_INTENTOS", "3")),
            dry_run=dry,
            telegram_bot_token=os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(),
            telegram_chat_id=os.environ.get("TELEGRAM_CHAT_ID", "").strip(),
        )
