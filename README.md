# Bot · Alta automática de colectivos

Cuando se confirma el pago de `/alta` (PayPal automático, o Bizum tras «He recibido el Bizum»), este módulo da de alta el colectivo en **app.pappeletas.com**. Usa las mismas llamadas que la propia web (`api.pappeletas.com`). El registro de colectivo no usa captcha.

| Paso | Llamada | Sesión |
|---|---|---|
| 1. Cuenta | `POST /auth/collective` | — |
| 2. Información básica (móvil, email público y forma de pago) | `PUT /collective/me` | colectivo |
| 3. Responsable (nombre y apellidos del pagador) | `PUT /collective/me/legal-representative` | colectivo |
| 4. Licencia Premium por 12 meses | `PUT /admin/collectives/:id/license` | admin |
| 5. Verificación | `GET /admin/collectives/:id` | admin |
| 6. Email de acceso al cliente | Mandrill | — |

## Garantías
- **Idempotente por referencia del alta.** El id del colectivo es `uuid5(referencia)` y cada paso se marca en SQLite. Si un alta se repite, no se duplica nada y no se vuelve a enviar el email.
- **Reanudable.** Si falla a mitad, el siguiente intento continúa desde el paso pendiente.
- **Reintentos.** Por defecto 3, con esperas de 1, 5 y 15 minutos y solo ante errores de red, 429 o 5xx. Los 4xx de negocio no se reintentan.
- **Aviso a info@** si el alta acaba en `parcial` o `error`.
- **Recompra.** Si el email ya tiene cuenta (un alta anterior del bot o un colectivo que ya existía en la plataforma), no se crea otra cuenta ni se toca su contraseña ni su licencia. El alta queda como `recompra` y se avisa a info@ (para asignar el nuevo sorteo o saldo al colectivo existente) y al cliente, sin contraseña temporal.
- **Contraseña provisional.** Es aleatoria, de 14 caracteres, con mayúscula, número y símbolo. Solo viaja en el email al cliente. Mientras el alta está a medias se guarda **cifrada** (Fernet), porque hace falta para entrar como el colectivo, y se **borra** al terminar, sea cual sea el resultado.
- **Dry-run por defecto.** Sin `--real` no llama a la plataforma ni envía emails: solo valida y muestra el plan.

## Instalación en el servidor del bot
```bash
cp -r bot-alta-colectivo /opt/pappeletas-bot/alta_colectivo_pkg
cd /opt/pappeletas-bot/alta_colectivo_pkg
pip install -r requirements.txt
cp .env.example .env            # rellena las credenciales del admin, MANDRILL_API_KEY…
python -m alta_colectivo nueva-clave   # pega el resultado en ALTA_STATE_KEY
```
Si el bot corre en Docker, monta un volumen para `ALTA_STATE_DB`, porque el estado debe sobrevivir a los reinicios.

## Uso
```bash
set -a; . ./.env; set +a
python -m alta_colectivo procesar evento.json          # dry-run: muestra el plan
python -m alta_colectivo procesar evento.json --real   # alta real
python -m alta_colectivo estado PAP-XXXXXX             # estado local (sin contraseña)
python -m alta_colectivo worker --real --cada 30       # bucle sobre la cola de la WEB (cuando exista)
```
Formato de `evento.json` en `ejemplo_evento.json`. Datos mínimos: `nombre_colectivo`, `nombre`, `apellidos`, `email` y `telefono` (móvil español), más `referencia` y `metodo_pago`.

## Integración en el bot actual
Opción A, desde el código Python del bot:
```python
from alta_colectivo.__main__ import _servicio, procesar_evento
from alta_colectivo.config import Config

svc = _servicio(Config.desde_entorno(dry_run=False))
resultado = procesar_evento(svc, evento_dict, dry_run=False)   # dict con estado ok/parcial/…
```
Opción B, como proceso aparte: `python -m alta_colectivo worker --real` (systemd o un contenedor más).

Disparo: el bot **consulta** la cola de la WEB (pull), así que no le afecta que cambie la URL de trycloudflare. Hasta que la WEB tenga la cola (`bot_tareas`, spec §7), se puede lanzar a mano con `procesar` usando los datos del email de "PayPal cobrado" o "Bizum pendiente".

## Tests
```bash
pip install pytest && python -m pytest -q tests     # 7 tests, API simulada en memoria
```

## Límites conocidos
- La plataforma no tiene "cambio de contraseña obligatorio en el primer acceso". El email lo recomienda.
- Rutas y payloads sacados del JS público de la web (30-nov-2026). Si la plataforma cambia, solo hay que tocar `api.py`.
- Los nombres exactos de los campos en `GET /admin/collectives/:id` (email y licencia) se confirmarán con el alta de prueba. La verificación los busca en varias claves.
