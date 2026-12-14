"""Monitor y avisos por Telegram (mismo patrón que pappeletas-centux-bot-v2).

Incluye:
- Envío con reintentos y fallback Markdown -> HTML -> texto plano (sin filtrar nunca el token).
- Avisos de arranque, parada, estado/watchdog y eventos en vivo.
- Heartbeat en segundo plano (fichero + ping periódico opcional).
- Escucha de comandos restringida al TELEGRAM_CHAT_ID configurado (/status, /estado, /ultimas, /help).
"""
from __future__ import annotations

import datetime as dt
import html
import logging
import re
import socket
import threading
import time
from collections.abc import Callable
from pathlib import Path

import requests

log = logging.getLogger(__name__)


class TelegramMonitor:
    def __init__(self, token: str, chat_id: str, hb_path: str = "/data/heartbeat.txt", fresh_secs: int = 300):
        self.token = token
        self.chat_id = str(chat_id)
        self.hb_path = hb_path
        self.fresh_secs = fresh_secs
        self.start_time = time.time()
        self.stats = {
            "procesadas": 0,
            "errores": 0,
            "last_loop": time.time(),
        }
        self._stop_listening = False
        self._listener_thread: threading.Thread | None = None

    def tick(self) -> None:
        self.stats["last_loop"] = time.time()

    def track_ok(self) -> None:
        self.stats["procesadas"] += 1

    def track_error(self) -> None:
        self.stats["errores"] += 1

    def _redact(self, s: object) -> str:
        text = str(s)
        return text.replace(self.token, "<TOKEN>") if self.token else text

    @staticmethod
    def _md_to_html(text: str) -> str:
        out = html.escape(text)
        out = re.sub(r"```\n?(.*?)\n?```", lambda m: f"<pre>{m.group(1)}</pre>", out, flags=re.S)
        out = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", out)
        out = re.sub(r"\*([^*\n]+)\*", r"<b>\1</b>", out)
        return out

    def _post(self, url: str, data: dict, attempts: int = 3) -> requests.Response:
        last: Exception | None = None
        for i in range(attempts):
            try:
                r = requests.post(url, data=data, timeout=10)
                if r.status_code < 500:
                    return r
                last = RuntimeError(f"HTTP {r.status_code}")
            except requests.RequestException as exc:
                last = exc
            time.sleep(1.5 * (i + 1))
        assert last is not None
        raise last

    def send(self, text: str, parse_mode: str | None = "Markdown") -> bool:
        if not self.token or not self.chat_id:
            return False
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        base = {"chat_id": self.chat_id, "disable_web_page_preview": True}

        attempts: list[tuple[str | None, str]] = []
        if parse_mode:
            attempts.append((parse_mode, text))
            if parse_mode == "Markdown":
                attempts.append(("HTML", self._md_to_html(text)))
        attempts.append((None, text))

        for mode, body in attempts:
            data = dict(base, text=body)
            if mode:
                data["parse_mode"] = mode
            try:
                r = self._post(url, data)
                if r.ok:
                    return True
                log.warning("Telegram envío falló (%s): %s %s", mode, r.status_code, self._redact(r.text[:200]))
            except Exception as exc:  # noqa: BLE001
                log.warning("Telegram envío error (%s): %s", mode, self._redact(exc))
        return False

    def notify_start(self, extra: str = "") -> None:
        msg = "🚀 *Bot Altas iniciado*"
        if extra:
            msg += f"\n{extra}"
        self.send(msg)

    def notify_stop(self, reason: str = "Parada solicitada", error: object | None = None) -> None:
        ahora = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        msg = f"🛑 *BOT ALTAS DETENIDO*\n\n📋 *Motivo:* `{reason}`\n⏰ *Hora:* `{ahora}`"
        if error:
            msg += f"\n\n⚠️ *Detalle del error:*\n```\n{str(error)[:500]}\n```"
        self.send(msg)

    def status(self) -> None:
        host = socket.gethostname()
        loop_age = time.time() - self.stats["last_loop"]
        is_stuck = loop_age > (self.fresh_secs * 2)
        status_icon = "🛑 STUCK" if is_stuck else "✅ OK"
        uptime = str(dt.timedelta(seconds=int(time.time() - self.start_time)))
        msg = (
            f"*Bot Altas Status: {status_icon}*\n"
            f"💻 Host: `{host}`\n"
            f"⏱️ Uptime: `{uptime}`\n"
            f"🔄 Last Loop: `{int(loop_age)}s ago`\n"
            f"✅ Altas OK: `{self.stats['procesadas']}` | ❌ Errores: `{self.stats['errores']}`"
        )
        self.send(msg)

    def start_listening(self, callback: Callable[[str, str], None]) -> None:
        self._stop_listening = False
        self._listener_thread = threading.Thread(
            target=self._poll_updates, args=(callback,), daemon=True, name="TelegramListener"
        )
        self._listener_thread.start()

    def stop_listening(self) -> None:
        self._stop_listening = True

    def _poll_updates(self, callback: Callable[[str, str], None]) -> None:
        offset = 0
        url = f"https://api.telegram.org/bot{self.token}/getUpdates"
        while not self._stop_listening:
            try:
                r = requests.get(url, params={"offset": offset, "timeout": 30}, timeout=40)
                result = r.json()
                if not result.get("ok"):
                    time.sleep(5)
                    continue
                for update in result.get("result", []):
                    offset = update["update_id"] + 1
                    msg = update.get("message") or {}
                    text = (msg.get("text") or "").strip()
                    chat_id = str((msg.get("chat") or {}).get("id", ""))
                    if chat_id != self.chat_id or not text.startswith("/"):
                        continue

                    def _run(t: str = text, c: str = chat_id) -> None:
                        try:
                            callback(t, c)
                        except Exception:  # noqa: BLE001
                            log.exception("Error ejecutando comando Telegram '%s'", t)

                    threading.Thread(target=_run, daemon=True).start()
            except Exception as exc:  # noqa: BLE001
                log.warning("Telegram polling error: %s", self._redact(exc))
                time.sleep(5)


class Heartbeat:
    def __init__(self, hb_path: str, interval: int = 300, on_tick: Callable[[], None] | None = None):
        self.hb_path = hb_path
        self.interval = float(interval)
        self.on_tick = on_tick
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True, name="HeartbeatThread")

    def _touch(self) -> None:
        p = Path(self.hb_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(dt.datetime.now(dt.timezone.utc).isoformat())

    def _run(self) -> None:
        next_t = time.monotonic() + self.interval
        while not self._stop.is_set():
            now = time.monotonic()
            if now >= next_t:
                try:
                    self._touch()
                    if self.on_tick:
                        self.on_tick()
                except Exception:  # noqa: BLE001
                    pass
                next_t += self.interval
                if now > next_t + self.interval:
                    skips = int((now - next_t) // self.interval) + 1
                    next_t += skips * self.interval
            self._stop.wait(0.5)

    def start(self) -> "Heartbeat":
        try:
            self._touch()
        except Exception:  # noqa: BLE001
            pass
        if not self._t.is_alive():
            self._t.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._t.join(timeout=2)
