"""Emails: acceso al cliente y alertas a info@. Usa Mandrill (el mismo proveedor que la web)."""
from __future__ import annotations

import html
import logging
from typing import Protocol

import requests

log = logging.getLogger(__name__)


class Notificador(Protocol):
    def enviar(self, para: str, asunto: str, html_cuerpo: str, responder_a: str | None = None) -> None: ...


class MandrillNotificador:
    URL = "https://mandrillapp.com/api/1.0/messages/send"

    def __init__(self, api_key: str, remitente: str):
        if not api_key:
            raise RuntimeError("Falta MANDRILL_API_KEY")
        self.api_key = api_key
        self.remitente = remitente

    def enviar(self, para: str, asunto: str, html_cuerpo: str, responder_a: str | None = None) -> None:
        msg = {"from_email": self.remitente, "from_name": "Pappeletas", "to": [{"email": para}],
               "subject": asunto, "html": html_cuerpo, "track_opens": False, "track_clicks": False}
        if responder_a:
            msg["headers"] = {"Reply-To": responder_a}
        r = requests.post(self.URL, json={"key": self.api_key, "message": msg}, timeout=20)
        r.raise_for_status()
        res = r.json()
        estado = res[0].get("status") if isinstance(res, list) and res else None
        if estado not in ("sent", "queued", "scheduled"):
            raise RuntimeError(f"Mandrill no envió el email: {res}")


class NotificadorLog:
    """Para dry-run y tests: no envía nada, solo registra (sin la contraseña)."""

    def __init__(self) -> None:
        self.enviados: list[dict] = []

    def enviar(self, para: str, asunto: str, html_cuerpo: str, responder_a: str | None = None) -> None:
        self.enviados.append({"para": para, "asunto": asunto, "html": html_cuerpo})
        log.info("[email simulado] para=%s asunto=%s", para, asunto)


def _p(t: str) -> str:
    return f'<p style="margin:8px 0;font-size:15px;line-height:1.5">{t}</p>'


def _fila(k: str, v: str) -> str:
    return f'<p style="margin:4px 0;font-size:14px"><strong style="color:#475569">{html.escape(k)}:</strong> {html.escape(v)}</p>'


def _marco(cuerpo: str) -> str:
    return ('<div style="font-family:Arial,sans-serif;padding:24px;color:#0f172a;max-width:560px">'
            '<p style="font-size:12px;font-weight:bold;color:#0284c7">PAPPELETAS</p>' + cuerpo + "</div>")


def email_acceso(nombre: str, colectivo: str, referencia: str, login_url: str, usuario: str, pwd: str) -> tuple[str, str]:
    asunto = f"¡{colectivo} ya está activado en Pappeletas!"
    cuerpo = (
        _p(f"Hola {html.escape(nombre)}:")
        + _p(f"Hemos recibido tu pago ({html.escape(referencia)}) y tu cuenta ya está creada con licencia <strong>Premium</strong>. Ya puedes entrar y configurar tu sorteo:")
        + _fila("Acceso", login_url) + _fila("Usuario", usuario) + _fila("Contraseña provisional", pwd)
        + f'<p style="margin:16px 0"><a href="{html.escape(login_url)}" style="background:#0059F2;color:#fff;padding:12px 20px;border-radius:999px;text-decoration:none;font-weight:bold">Entrar en Pappeletas</a></p>'
        + _p("Por seguridad, <strong>cambia la contraseña la primera vez que entres</strong> (Perfil › Contraseña). Si tienes cualquier duda, responde a este email.")
    )
    return asunto, _marco(cuerpo)


def email_alerta(referencia: str, colectivo: str, email: str, estado: str, error: str, pasos: dict) -> tuple[str, str]:
    asunto = f"⚠️ Alta automática {estado}: {colectivo} ({referencia})"
    hechos = ", ".join(pasos) or "ninguno"
    cuerpo = (
        _p("El bot no ha podido completar el alta automática. Revísala y termínala a mano si hace falta.")
        + _fila("Referencia", referencia) + _fila("Colectivo", colectivo) + _fila("Email", email)
        + _fila("Estado", estado) + _fila("Pasos completados", hechos) + _fila("Error", error[:500])
    )
    return asunto, _marco(cuerpo)


def email_recompra_cliente(nombre: str, colectivo: str, referencia: str, login_url: str, usuario: str) -> tuple[str, str]:
    """Para un colectivo que ya tenía cuenta: confirma el pago y NO incluye ninguna contraseña."""
    asunto = f"Hemos recibido tu pago · {colectivo}"
    cuerpo = (
        _p(f"Hola {html.escape(nombre)}:")
        + _p(f"Hemos recibido tu pago ({html.escape(referencia)}). Tu colectivo ya tiene cuenta en Pappeletas, así que "
             "<strong>no hemos creado una nueva</strong>: lo añadimos a tu cuenta actual y te escribiremos si necesitamos algún dato.")
        + _fila("Acceso", login_url) + _fila("Usuario", usuario)
        + _p("Entra con tu contraseña de siempre. Si no la recuerdas, usa «¿Has olvidado tu contraseña?» en la pantalla de acceso.")
        + f'<p style="margin:16px 0"><a href="{html.escape(login_url)}" style="background:#0059F2;color:#fff;padding:12px 20px;border-radius:999px;text-decoration:none;font-weight:bold">Entrar en Pappeletas</a></p>'
        + _p("Si tienes cualquier duda, responde a este email.")
    )
    return asunto, _marco(cuerpo)


def email_recompra_info(referencia: str, colectivo: str, email: str, metodo_pago: str, motivo: str,
                        collective_id: str | None) -> tuple[str, str]:
    asunto = f"🔁 Recompra: {colectivo} ({referencia})"
    cuerpo = (
        _p("Ha pagado un colectivo que <strong>ya tenía cuenta</strong>. El bot no ha creado otra ni ha tocado su "
           "contraseña ni su licencia. Asigna la compra (nuevo sorteo o saldo) a su cuenta actual.")
        + _fila("Referencia", referencia) + _fila("Colectivo (según el pago)", colectivo) + _fila("Email", email)
        + _fila("Pago", metodo_pago) + _fila("Id del colectivo", collective_id or "buscar por email en el panel")
        + _fila("Motivo", motivo[:500])
    )
    return asunto, _marco(cuerpo)


def email_posible_duplicado(referencia: str, colectivo: str, email: str, collective_id: str,
                            existentes: list[dict]) -> tuple[str, str]:
    asunto = f"⚠️ Posible duplicado: {colectivo} ({referencia})"
    filas = "".join(
        _fila("Existente", f"{c.get('name', '').strip()} · {c.get('email') or 'sin email'} · id {c.get('id')} · alta {str(c.get('registeredAt') or '')[:10]}")
        for c in existentes[:10]
    )
    cuerpo = (
        _p("Ha pagado un colectivo que <strong>se llama igual</strong> que otro ya registrado, pero con <strong>otro email</strong>. "
           "El bot ha seguido con el alta normal. Revisa si es el mismo colectivo: si lo es, une la compra a la cuenta "
           "antigua y avisa al cliente; si no, no hay que hacer nada.")
        + _fila("Referencia", referencia) + _fila("Nuevo", f"{colectivo} · {email} · id {collective_id}") + filas
    )
    return asunto, _marco(cuerpo)


def notificar_telegram(token: str, chat_id: str, texto: str) -> bool:
    """Envía un aviso opcional por Telegram (misma vía de alertas que el bot de ventas). Nunca incluye contraseñas."""
    if not token or not chat_id:
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        r = requests.post(url, data={"chat_id": chat_id, "text": texto, "disable_web_page_preview": True}, timeout=10)
        if not r.ok:
            log.warning("Telegram aviso falló (%s): %s", r.status_code, r.text[:200].replace(token, "<TOKEN>"))
            return False
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("Telegram aviso error: %s", str(exc).replace(token, "<TOKEN>"))
        return False


def obtener_chats_telegram(token: str) -> list[dict]:
    """Consulta getUpdates para descubrir chat_id recientes del bot."""
    url = f"https://api.telegram.org/bot{token}/getUpdates"
    r = requests.get(url, timeout=10)
    if not r.ok:
        raise RuntimeError(f"Telegram respondió {r.status_code}: {r.text[:200].replace(token, '<TOKEN>')}")
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram devolvió error: {str(data)[:200]}")
    vistos: dict[str, dict] = {}
    for upd in data.get("result") or []:
        msg = upd.get("message") or upd.get("channel_post") or upd.get("my_chat_member") or {}
        chat = msg.get("chat") or {}
        cid = chat.get("id")
        if cid is None:
            continue
        nombre = chat.get("title") or " ".join(p for p in (chat.get("first_name"), chat.get("last_name")) if p) or "-"
        vistos[str(cid)] = {
            "chat_id": str(cid),
            "tipo": chat.get("type", ""),
            "nombre": nombre,
            "username": chat.get("username") or "",
        }
    return list(vistos.values())
