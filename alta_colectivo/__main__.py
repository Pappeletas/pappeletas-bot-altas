"""CLI.

  python -m alta_colectivo procesar evento.json [--real]   # una alta (por defecto dry-run)
  python -m alta_colectivo worker [--real] [--cada 30]     # bucle sobre la cola de la WEB
  python -m alta_colectivo estado PAP-XXXX                 # ver el estado local de un alta
  python -m alta_colectivo nueva-clave                     # genera ALTA_STATE_KEY
  python -m alta_colectivo telegram-chat-id                # descubre TELEGRAM_CHAT_ID tras escribir al bot
  python -m alta_colectivo telegram-test                   # envía un mensaje de prueba a Telegram
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import time

from cryptography.fernet import Fernet

from .api import PappeletasApi
from .config import Config
from .models import AltaEvento, DatosInvalidos
from .notifier import MandrillNotificador, NotificadorLog, notificar_telegram, obtener_chats_telegram
from .service import AltaService
from .state import EstadoAltas
from .telegram_bot import Heartbeat, TelegramMonitor

log = logging.getLogger("alta_colectivo")

COOLDOWN_ERROR_COLA_SEG = 900  # 15 minutos entre avisos repetidos de caída de cola


def _credenciales_telegram(cfg: Config | None = None) -> tuple[str, str]:
    token = (cfg.telegram_bot_token if cfg else "") or os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = (cfg.telegram_chat_id if cfg else "") or os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    return token, chat_id


def _enviar_telegram(texto: str, cfg: Config | None = None) -> bool:
    token, chat_id = _credenciales_telegram(cfg)
    return notificar_telegram(token, chat_id, texto)


def _formatear_evento_vivo(tipo: str, datos: dict) -> str | None:
    if tipo == "inicio":
        ref = datos.get("referencia") or "?"
        col = datos.get("colectivo") or "?"
        email = datos.get("email") or "?"
        pago = datos.get("metodo_pago") or "?"
        previos = datos.get("pasos_previos") or []
        lineas = [f"⏳ Bot Altas · INICIANDO", f"Ref: {ref}", f"Colectivo: {col}", f"Email: {email}", f"Pago: {pago}"]
        if previos:
            lineas.append(f"Reanudando tras: {', '.join(previos)}")
        return "\n".join(lineas)
    if tipo == "reintento":
        ref = datos.get("referencia") or "?"
        col = datos.get("colectivo") or "?"
        intento = datos.get("intento", "?")
        max_i = datos.get("max_intentos", "?")
        espera = datos.get("espera", "?")
        err = str(datos.get("error") or "")[:250]
        return (
            f"🔄 Bot Altas · REINTENTO {intento}/{max_i}\n"
            f"Ref: {ref} ({col})\n"
            f"Error: {err}\n"
            f"Siguiente intento en {espera}s"
        )
    return None


def _servicio(cfg: Config) -> AltaService:
    notif = NotificadorLog() if cfg.dry_run else MandrillNotificador(cfg.mandrill_api_key, cfg.email_remitente)

    def _on_evento(tipo: str, datos: dict) -> None:
        if cfg.dry_run:
            return
        texto = _formatear_evento_vivo(tipo, datos)
        if texto:
            _enviar_telegram(texto, cfg)

    return AltaService(
        PappeletasApi(cfg.api_base_url), EstadoAltas(cfg.state_db_path, cfg.state_key), notif,
        admin_email=cfg.admin_email, admin_password=cfg.admin_password,
        licencia_id=cfg.licencia_identificador, licencia_nombre=cfg.licencia_nombre,
        licencia_meses=cfg.licencia_meses, login_url=cfg.app_login_url,
        email_alertas=cfg.email_alertas, max_intentos=cfg.max_intentos,
        on_evento=_on_evento,
    )


def _avisar_telegram(datos: dict, res: dict) -> None:
    estado = res.get("estado", "?")
    icono = {"ok": "✅", "recompra": "🔁"}.get(estado, "⚠️")
    ref = res.get("referencia") or datos.get("referencia") or "?"
    col = datos.get("nombre_colectivo") or "?"
    email = datos.get("email") or "?"
    pasos = ", ".join((res.get("pasos") or {}).keys()) or "ninguno"
    lineas = [f"{icono} Bot Altas · {estado.upper()}", f"Ref: {ref}", f"Colectivo: {col}", f"Email: {email}", f"Pasos: {pasos}"]
    if res.get("error"):
        lineas.append(f"Error: {str(res['error'])[:300]}")
    _enviar_telegram("\n".join(lineas))


def procesar_evento(svc: AltaService, datos: dict, dry_run: bool) -> dict:
    try:
        ev = AltaEvento.desde_dict(datos)
    except DatosInvalidos as exc:
        res = {"referencia": datos.get("referencia"), "estado": "datos_invalidos", "error": str(exc)}
        if not dry_run:
            _avisar_telegram(datos, res)
        return res
    if dry_run:
        r = svc.plan(ev)
        return {**r.a_dict(), "plan": r.plan}
    res = svc.procesar(ev).a_dict()
    _avisar_telegram(datos, res)
    return res


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="alta_colectivo")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("procesar"); a.add_argument("fichero"); a.add_argument("--real", action="store_true")
    w = sub.add_parser("worker"); w.add_argument("--real", action="store_true"); w.add_argument("--cada", type=int, default=30)
    e = sub.add_parser("estado"); e.add_argument("referencia")
    sub.add_parser("nueva-clave")
    sub.add_parser("telegram-chat-id")
    sub.add_parser("telegram-test")
    args = p.parse_args(argv)

    if args.cmd == "nueva-clave":
        print(Fernet.generate_key().decode())
        return 0

    if args.cmd == "telegram-chat-id":
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        if not token:
            print("Falta TELEGRAM_BOT_TOKEN en el entorno (o en .env).", file=sys.stderr)
            return 1
        chats = obtener_chats_telegram(token)
        if not chats:
            print("No hay mensajes recientes. Abre tu bot en Telegram, envíale un 'hola' y vuelve a ejecutar este comando.")
            return 1
        print(json.dumps(chats, indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "telegram-test":
        token, chat_id = _credenciales_telegram()
        if not token or not chat_id:
            print("Faltan TELEGRAM_BOT_TOKEN y/o TELEGRAM_CHAT_ID en el entorno (o en .env).", file=sys.stderr)
            return 1
        ok = notificar_telegram(token, chat_id, "🔔 Bot Altas · Conexión con Telegram verificada correctamente.")
        if ok:
            print("Mensaje de prueba enviado a Telegram.")
            return 0
        print("No se pudo enviar el mensaje de prueba. Revisa los logs.", file=sys.stderr)
        return 1

    real = getattr(args, "real", False)
    cfg = Config.desde_entorno(dry_run=not real)
    svc = _servicio(cfg)

    if args.cmd == "estado":
        fila = svc.estado.obtener(args.referencia.upper())
        if fila:
            fila.pop("pwd_cifrada", None)
        print(json.dumps(fila, indent=2, ensure_ascii=False, default=str))
        return 0

    if args.cmd == "procesar":
        with open(args.fichero, encoding="utf-8") as fh:
            datos = json.load(fh)
        res = procesar_evento(svc, datos, cfg.dry_run)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res["estado"] in ("ok", "recompra", "dry_run") else 1

    # worker
    from .web_queue import ColaWeb
    cola = ColaWeb(cfg.web_queue_url, cfg.web_queue_secret)
    modo = "REAL" if real else "DRY-RUN"
    log.info("Worker de altas iniciado (%s)", modo)

    token, chat_id = _credenciales_telegram(cfg)
    hb_path = os.environ.get("HEARTBEAT_PATH", "/data/heartbeat.txt")
    hb_interval = int(os.environ.get("HEARTBEAT_INTERVAL", "300"))
    hb_ping = os.environ.get("TELEGRAM_HEARTBEAT_PING", "1") != "0"

    monitor: TelegramMonitor | None = None
    hb: Heartbeat | None = None
    if token and chat_id:
        monitor = TelegramMonitor(token, chat_id, hb_path=hb_path, fresh_secs=max(hb_interval, args.cada * 2))
        monitor.notify_start(f"Modo: `{modo}` | Cola cada `{args.cada}s`")
        hb = Heartbeat(hb_path, interval=hb_interval, on_tick=(monitor.status if hb_ping else None)).start()

        def _handle_cmd(text: str, _cid: str) -> None:
            parts = text.split()
            cmd = parts[0].split("@")[0].lower()
            if cmd in ("/status", "/start"):
                monitor.status()
            elif cmd == "/estado":
                if len(parts) < 2:
                    monitor.send("Uso: `/estado PAP-XXXXXX`")
                    return
                ref = parts[1].strip().upper()
                fila = svc.estado.obtener(ref)
                if not fila:
                    monitor.send(f"ℹ️ No existe ningún alta con referencia `{ref}`.")
                    return
                pasos = ", ".join((fila.get("pasos") or {}).keys()) or "ninguno"
                msg = (
                    f"📋 *Alta `{ref}`*\n"
                    f"Estado: `{fila['estado']}`\n"
                    f"Email: `{fila['email']}`\n"
                    f"Pasos: `{pasos}`\n"
                    f"Intentos: `{fila['intentos']}`"
                )
                if fila.get("ultimo_error"):
                    msg += f"\nError: `{str(fila['ultimo_error'])[:250]}`"
                monitor.send(msg)
            elif cmd == "/ultimas":
                filas = svc.estado.ultimas(10)
                if not filas:
                    monitor.send("ℹ️ Todavía no hay altas registradas.")
                    return
                lineas = ["📊 *Últimas altas*", ""]
                for f in filas:
                    ic = "✅" if f["estado"] == "ok" else ("⏳" if f["estado"] == "en_curso" else "⚠️")
                    lineas.append(f"{ic} `{f['referencia']}` · `{f['estado']}` · {f['email']}")
                monitor.send("\n".join(lineas))
            elif cmd == "/help":
                monitor.send(
                    "🤖 *Comandos Bot Altas*\n"
                    "`/status` — Estado, uptime y contador\n"
                    "`/ultimas` — Últimas 10 altas\n"
                    "`/estado PAP-XXXX` — Detalle de un alta"
                )

        monitor.start_listening(_handle_cmd)

    ejecutando = True

    def _parar(signum: int, _frame: object) -> None:
        nonlocal ejecutando
        ejecutando = False
        log.info("Señal %s recibida, deteniendo worker...", signum)

    signal.signal(signal.SIGINT, _parar)
    signal.signal(signal.SIGTERM, _parar)

    cola_en_error = False
    ultimo_aviso_error = 0.0
    try:
        while ejecutando:
            if monitor:
                monitor.tick()
            try:
                tareas = cola.pedir_tareas()
                if cola_en_error:
                    cola_en_error = False
                    if monitor:
                        monitor.send("✅ *Bot Altas* · Conexión con la cola de la WEB recuperada")
                for tarea in tareas:
                    res = procesar_evento(svc, tarea.get("alta") or {}, cfg.dry_run)
                    if monitor:
                        if res["estado"] in ("ok", "dry_run"):
                            monitor.track_ok()
                        else:
                            monitor.track_error()
                    if not cfg.dry_run:
                        cola.informar(tarea["tarea_id"], res)
                    log.info("Tarea %s -> %s", tarea.get("tarea_id"), res["estado"])
            except Exception as exc:  # noqa: BLE001 - el worker no se cae; lo reintenta en la siguiente vuelta
                log.exception("Error consultando la cola de la WEB")
                if monitor:
                    monitor.track_error()
                ahora = time.monotonic()
                if not cola_en_error or (ahora - ultimo_aviso_error) >= COOLDOWN_ERROR_COLA_SEG:
                    cola_en_error = True
                    ultimo_aviso_error = ahora
                    if monitor:
                        monitor.send(
                            f"⚠️ *Bot Altas* · Error consultando la cola de la WEB\n"
                            f"`{type(exc).__name__}: {str(exc)[:250]}`"
                        )
            for _ in range(args.cada):
                if not ejecutando:
                    break
                time.sleep(1)
    finally:
        if hb:
            hb.stop()
        if monitor:
            monitor.stop_listening()
            monitor.notify_stop("Parada del contenedor / worker")
    return 0


if __name__ == "__main__":
    sys.exit(main())
