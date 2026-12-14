import pytest
from cryptography.fernet import Fernet

from alta_colectivo.api import ApiError, EmailYaExiste, Sesion
from alta_colectivo.models import AltaEvento, DatosInvalidos, normalizar_movil
from alta_colectivo.notifier import NotificadorLog
from alta_colectivo.passwords import cumple_politica, generar
from alta_colectivo.service import AltaService
from alta_colectivo.state import EstadoAltas

DATOS = {"referencia": "pap-test-01", "metodo_pago": "PayPal", "nombre_colectivo": "  CD  Horizonte ",
         "nombre": "Ana", "apellidos": "Pérez García", "email": "Ana@Ejemplo.ES", "telefono": "+34 600 11 22 33"}


class FakeApi:
    """Simula api.pappeletas.com en memoria."""

    def __init__(self, fallar_perfil=0, email_ocupado=False, existentes=None):
        self.colectivos = {}
        self.existentes = existentes or []  # colectivos que ya estaban en la plataforma (listado admin)
        self.llamadas = []
        self.fallar_perfil = fallar_perfil
        self.email_ocupado = email_ocupado

    def login(self, email, password):
        self.llamadas.append("login")
        if email == "admin@p.es":
            return Sesion("admin")
        for c in self.colectivos.values():
            if c["email"] == email and c["pwd"] == password:
                return Sesion(c["id"])
        raise ApiError(401, "api.auth.login.invalid_credentials")

    def registrar_colectivo(self, cid, email, pwd, nombre, acepta_patrocinio=True):
        self.llamadas.append("registrar")
        if self.email_ocupado or any(c["email"] == email for c in self.colectivos.values()):
            raise EmailYaExiste(400, "pappeletas.user.email_already_exists")
        self.colectivos[cid] = {"id": cid, "email": email, "pwd": pwd, "name": nombre, "license": {}}

    def obtener_mi_colectivo(self, s):
        return {k: v for k, v in self.colectivos[s.token].items() if k != "pwd"}

    def actualizar_informacion_basica(self, s, actual, **kw):
        self.llamadas.append("perfil")
        if self.fallar_perfil:
            self.fallar_perfil -= 1
            raise ApiError(503, "temporal")
        self.colectivos[s.token].update(phone=kw["telefono"], contactEmail=kw["email_publico"], paypal=kw["paypal"])

    def actualizar_representante(self, s, cid, nombre, email, tel):
        self.llamadas.append("responsable")
        self.colectivos[cid]["legal"] = {"name": nombre, "email": email, "phone": tel}

    def listar_colectivos_admin(self, s):
        return list(self.existentes) + [{"id": c["id"], "name": c["name"], "email": c["email"]} for c in self.colectivos.values()]

    def tipos_licencia(self, s):
        return [{"identificator": "basic", "name": "Básico"}, {"identificator": "premium", "name": "Premium"}]

    def obtener_colectivo_admin(self, s, cid):
        c = self.colectivos.get(cid)
        return {k: v for k, v in c.items() if k != "pwd"} if c else None

    def actualizar_licencia(self, s, cid, *, inicio, fin, licencia_id, codigo_cliente, actual=None):
        self.llamadas.append("licencia")
        self.colectivos[cid]["license"] = {"startsAt": inicio, "expiresAt": fin, "licenseTypeIdentificator": licencia_id}


@pytest.fixture
def estado(tmp_path):
    return EstadoAltas(str(tmp_path / "e.sqlite3"), Fernet.generate_key().decode())


def servicio(api, estado, notif=None):
    return AltaService(api, estado, notif or NotificadorLog(), admin_email="admin@p.es", admin_password="x",
                       login_url="https://app.pappeletas.com/login", email_alertas="info@p.es", dormir=lambda s: None)


def test_normaliza_y_valida():
    ev = AltaEvento.desde_dict(DATOS)
    assert ev.referencia == "PAP-TEST-01" and ev.email == "ana@ejemplo.es"
    assert ev.nombre_colectivo == "CD Horizonte" and ev.telefono == "+34600112233"
    assert ev.collective_id == AltaEvento.desde_dict(DATOS).collective_id  # determinista
    with pytest.raises(DatosInvalidos):
        normalizar_movil("912345678")  # fijo, no móvil
    with pytest.raises(DatosInvalidos):
        AltaEvento.desde_dict({**DATOS, "apellidos": ""})


def test_password_politica():
    for _ in range(50):
        assert cumple_politica(generar())


def test_alta_completa_e_idempotente(estado):
    api, notif = FakeApi(), NotificadorLog()
    svc = servicio(api, estado, notif)
    ev = AltaEvento.desde_dict(DATOS)
    r = svc.procesar(ev)
    assert r.estado == "ok"
    col = api.colectivos[ev.collective_id]
    assert col["phone"] == "+34600112233" and col["paypal"] is True
    assert col["legal"]["name"] == "Ana Pérez García"
    assert col["license"]["licenseTypeIdentificator"] == "premium"
    assert len(notif.enviados) == 1 and notif.enviados[0]["para"] == "ana@ejemplo.es"
    assert estado.leer_password(ev.referencia) is None  # la contraseña no se queda guardada
    # Segunda vez: no repite nada ni manda otro email
    n = len(api.llamadas)
    assert svc.procesar(ev).estado == "ok"
    assert len(api.llamadas) == n and len(notif.enviados) == 1


def test_reintenta_y_retoma_sin_duplicar(estado):
    api = FakeApi(fallar_perfil=2)
    r = servicio(api, estado).procesar(AltaEvento.desde_dict(DATOS))
    assert r.estado == "ok"
    assert api.llamadas.count("registrar") == 1  # la cuenta se crea una sola vez
    assert api.llamadas.count("perfil") == 3


def test_fallo_persistente_alerta(estado):
    api, notif = FakeApi(fallar_perfil=99), NotificadorLog()
    r = servicio(api, estado, notif).procesar(AltaEvento.desde_dict(DATOS))
    assert r.estado == "parcial" and "cuenta" in r.pasos
    assert notif.enviados[-1]["para"] == "info@p.es"
    assert estado.leer_password("PAP-TEST-01") is None


def test_email_ya_registrado_en_plataforma_es_recompra(estado):
    api, notif = FakeApi(email_ocupado=True), NotificadorLog()
    svc = servicio(api, estado, notif)
    r = svc.procesar(AltaEvento.desde_dict(DATOS))
    assert r.estado == "recompra"
    assert api.colectivos == {}  # no se crea ninguna cuenta
    assert not {"perfil", "responsable", "licencia"} & set(api.llamadas)
    assert sorted(e["para"] for e in notif.enviados) == ["ana@ejemplo.es", "info@p.es"]
    assert all("Contraseña" not in e["html"] for e in notif.enviados)  # sin contraseña temporal
    assert estado.leer_password("PAP-TEST-01") is None
    # Repetir el mismo evento no reenvía emails
    assert svc.procesar(AltaEvento.desde_dict(DATOS)).estado == "recompra"
    assert len(notif.enviados) == 2


def test_colectivo_que_vuelve_a_comprar_no_se_da_de_alta_otra_vez(estado):
    api, notif = FakeApi(), NotificadorLog()
    svc = servicio(api, estado, notif)
    primera = AltaEvento.desde_dict(DATOS)
    assert svc.procesar(primera).estado == "ok"
    pwd_original = api.colectivos[primera.collective_id]["pwd"]
    llamadas, enviados = len(api.llamadas), len(notif.enviados)

    r = svc.procesar(AltaEvento.desde_dict({**DATOS, "referencia": "pap-test-02"}))
    assert r.estado == "recompra"
    assert r.collective_id == primera.collective_id  # se asocia al colectivo existente
    assert len(api.colectivos) == 1 and len(api.llamadas) == llamadas  # ni una llamada a la plataforma
    assert api.colectivos[primera.collective_id]["pwd"] == pwd_original  # la contraseña no se toca
    nuevos = notif.enviados[enviados:]
    assert sorted(e["para"] for e in nuevos) == ["ana@ejemplo.es", "info@p.es"]
    assert all("Contraseña" not in e["html"] for e in nuevos)
    assert estado.obtener("PAP-TEST-02")["estado"] == "recompra"


def test_dry_run_no_llama_a_la_api(estado):
    api = FakeApi()
    r = servicio(api, estado).plan(AltaEvento.desde_dict(DATOS))
    assert r.estado == "dry_run" and len(r.plan) == 7 and api.llamadas == []
    assert all("pwd" not in linea.lower() for linea in r.plan)


def test_eventos_en_vivo_inicio_y_reintento(estado):
    eventos = []
    api = FakeApi(fallar_perfil=1)
    svc = AltaService(
        api, estado, NotificadorLog(), admin_email="admin@p.es", admin_password="x",
        login_url="https://app.pappeletas.com/login", email_alertas="info@p.es",
        dormir=lambda s: None, on_evento=lambda tipo, datos: eventos.append((tipo, datos)),
    )
    r = svc.procesar(AltaEvento.desde_dict(DATOS))
    assert r.estado == "ok"
    assert [t for t, _ in eventos] == ["inicio", "reintento"]
    assert eventos[0][1]["referencia"] == "PAP-TEST-01"
    assert eventos[1][1]["intento"] == 1
    assert "pwd" not in str(eventos).lower()


def test_telegram_avisos_flujo_y_datos_invalidos(estado, monkeypatch):
    from alta_colectivo import __main__ as cli

    enviados = []
    monkeypatch.setattr(cli, "_enviar_telegram", lambda texto, cfg=None: enviados.append(texto) or True)

    svc = servicio(FakeApi(), estado)
    res_ok = cli.procesar_evento(svc, DATOS, dry_run=False)
    assert res_ok["estado"] == "ok"
    assert any("Bot Altas · OK" in m for m in enviados)

    enviados.clear()
    res_bad = cli.procesar_evento(svc, {**DATOS, "apellidos": ""}, dry_run=False)
    assert res_bad["estado"] == "datos_invalidos"
    assert any("DATOS_INVALIDOS" in m for m in enviados)

    assert "INICIANDO" in (cli._formatear_evento_vivo("inicio", {"referencia": "PAP-1", "colectivo": "CD", "email": "a@b.es", "metodo_pago": "bizum"}) or "")
    assert "REINTENTO 1/3" in (cli._formatear_evento_vivo("reintento", {"referencia": "PAP-1", "colectivo": "CD", "intento": 1, "max_intentos": 3, "espera": 60, "error": "503"}) or "")


def test_mismo_nombre_otro_email_avisa_pero_da_de_alta(estado):
    viejo = {"id": "viejo-1", "name": "C.D. Horizonte", "email": "otro@club.es", "registeredAt": "2025-01-10T10:00:00+01:00"}
    api, notif = FakeApi(existentes=[viejo]), NotificadorLog()
    svc = servicio(api, estado, notif)
    ev = AltaEvento.desde_dict(DATOS)  # «CD Horizonte», otro email
    r = svc.procesar(ev)
    assert r.estado == "ok" and ev.collective_id in api.colectivos  # el alta sigue
    avisos = [e for e in notif.enviados if e["para"] == "info@p.es"]
    assert len(avisos) == 1 and "Posible duplicado" in avisos[0]["asunto"] and "otro@club.es" in avisos[0]["html"]
    # Reprocesar no repite el aviso
    svc.procesar(ev)
    assert len([e for e in notif.enviados if e["para"] == "info@p.es"]) == 1


def test_sin_nombre_repetido_no_hay_aviso(estado):
    api, notif = FakeApi(existentes=[{"id": "x", "name": "CD Horizonte Norte", "email": "n@club.es"}]), NotificadorLog()
    assert servicio(api, estado, notif).procesar(AltaEvento.desde_dict(DATOS)).estado == "ok"
    assert [e["para"] for e in notif.enviados] == ["ana@ejemplo.es"]
