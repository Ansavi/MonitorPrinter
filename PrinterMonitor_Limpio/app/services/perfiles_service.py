"""
Perfiles de contadores por fabricante/modelo.

Un perfil es un DATO (data/perfiles_contadores.json), no codigo: indica que
OID entrega el contador general y cuales entregan copias e impresiones B/N y
color. Para soportar una marca nueva se agrega un perfil al archivo, sin
programar. Un equipo usa el primer perfil cuyo OID de deteccion responde con
un numero (y cumple los requisitos del perfil), sin importar la marca.

Los valores se guardan como las demas metricas de produccion
(produccion_*), por lo que alimentan las fichas del dashboard, y el contador
general del perfil reemplaza al contador estandar en el dashboard.
"""
import asyncio
import json
import re
import time
from contextlib import closing
from pathlib import Path

from app.database import get_connection
from app.services.discovery_interpreter import ahora, guardar_metric
from app.services.snmp_service import snmp_get
from app.services.snmp_table_service import snmp_walk

RUTA_PERFILES = Path(__file__).resolve().parents[2] / "data" / "perfiles_contadores.json"
OID_COLORANTES = "1.3.6.1.2.1.43.12.1.1"
REDETECTAR_SEGUNDOS = 6 * 3600
MAX_CONCURRENTES = 10

CATEGORIAS = {
    "impresiones_bn": ("produccion_impresiones_bn", "Impresiones B/N"),
    "copias_bn": ("produccion_copias_bn", "Copias B/N"),
    "impresiones_color": ("produccion_impresiones_color", "Impresiones color"),
    "copias_color": ("produccion_copias_color", "Copias color"),
}

_cache_archivo = {"mtime": None, "perfiles": []}
_perfil_por_ip = {}  # ip -> (nombre del perfil o None, momento de la deteccion)


def cargar_perfiles():
    """Lee el archivo de perfiles; se recarga solo si cambia (sin reiniciar)."""
    try:
        mtime = RUTA_PERFILES.stat().st_mtime
    except OSError:
        return []

    if _cache_archivo["mtime"] != mtime:
        try:
            datos = json.loads(RUTA_PERFILES.read_text(encoding="utf-8"))
            _cache_archivo["perfiles"] = list(datos.get("perfiles", []))
        except (OSError, ValueError) as error:
            print(f"[PERFILES] No se pudo leer {RUTA_PERFILES.name}: {error}")
            _cache_archivo["perfiles"] = []
        _cache_archivo["mtime"] = mtime
        _perfil_por_ip.clear()

    return _cache_archivo["perfiles"]


async def sondear(ip, oid):
    """Devuelve ('ok', valor) | ('ausente', None) | ('error', None)."""
    resultado = await snmp_get(ip, oid)
    if not resultado.get("exito"):
        return "error", None
    for valor in (resultado.get("datos") or {}).values():
        texto = str(valor).strip()
        if re.fullmatch(r"-?\d+", texto):
            return "ok", int(texto)
    return "ausente", None


async def contar_colorantes(ip):
    resultado = await snmp_walk(ip, OID_COLORANTES)
    if not resultado.get("exito"):
        return None
    prefijo = OID_COLORANTES + ".4."
    return sum(
        1 for dato in (resultado.get("datos") or [])
        if str(dato["oid"]).startswith(prefijo)
    )


REQUISITOS_CONOCIDOS = {"colorantes_max", "descripcion_contiene"}
OID_SYS_DESCR = "1.3.6.1.2.1.1.1"
OID_HR_DEVICE_DESCR = "1.3.6.1.2.1.25.3.2.1.3"


async def descripcion_del_equipo(ip):
    """Modelo del equipo (hrDeviceDescr + sysDescr) en minusculas; None si no responde."""
    partes = []
    respondio = False
    for oid in (OID_HR_DEVICE_DESCR, OID_SYS_DESCR):
        resultado = await snmp_walk(ip, oid)
        if resultado.get("exito"):
            respondio = True
            partes.extend(str(d["valor"]) for d in (resultado.get("datos") or []))
    return " ".join(partes).lower() if respondio else None


async def detectar_perfil(ip, perfiles):
    """Devuelve (perfil o None, definitivo). Un error de red no es definitivo."""
    definitivo = True
    for perfil in perfiles:
        requisitos = perfil.get("requisitos") or {}
        desconocidos = set(requisitos) - REQUISITOS_CONOCIDOS
        if desconocidos:
            print(
                f"[PERFILES] Perfil '{perfil.get('nombre')}' ignorado: "
                f"requisito(s) no soportado(s) {sorted(desconocidos)}."
            )
            continue

        estado, _ = await sondear(ip, perfil["detectar"])
        if estado == "error":
            definitivo = False
            continue
        if estado != "ok":
            continue

        maximo = (perfil.get("requisitos") or {}).get("colorantes_max")
        if maximo is not None:
            cantidad = await contar_colorantes(ip)
            if cantidad is None:
                definitivo = False
                continue
            if cantidad > maximo:
                continue

        palabras = requisitos.get("descripcion_contiene")
        if palabras:
            descripcion = await descripcion_del_equipo(ip)
            if descripcion is None:
                definitivo = False
                continue
            if not any(str(p).lower() in descripcion for p in palabras):
                continue

        return perfil, True
    return None, definitivo


async def perfil_del_equipo(ip, perfiles):
    entrada = _perfil_por_ip.get(ip)
    if entrada and time.monotonic() - entrada[1] < REDETECTAR_SEGUNDOS:
        nombre = entrada[0]
        return next((p for p in perfiles if p["nombre"] == nombre), None)

    perfil, definitivo = await detectar_perfil(ip, perfiles)
    if definitivo:
        _perfil_por_ip[ip] = (perfil["nombre"] if perfil else None, time.monotonic())
    return perfil


async def leer_equipo(printer_id, ip, perfiles):
    perfil = await perfil_del_equipo(ip, perfiles)
    if perfil is None:
        return None

    fecha = ahora()
    lecturas = []  # (clave, nombre, categoria, valor, oid)

    oid_general = perfil.get("contador_general")
    if oid_general:
        estado, valor = await sondear(ip, oid_general)
        if estado == "ok" and valor >= 0:
            lecturas.append((
                "contador_general_perfil",
                "Contador general (perfil del fabricante)",
                "impresion", valor, oid_general,
            ))

    for categoria, oids in (perfil.get("produccion") or {}).items():
        clave, nombre = CATEGORIAS.get(categoria, (None, None))
        if not clave:
            continue
        for oid in oids:
            estado, valor = await sondear(ip, oid)
            if estado == "ok" and valor >= 0:
                lecturas.append((clave, nombre, "produccion", valor, oid))

    if not lecturas:
        return {"perfil": perfil["nombre"], "guardadas": 0}

    with closing(get_connection()) as connection:
        for clave, nombre, categoria, valor, oid in lecturas:
            guardar_metric(
                connection, printer_id, clave, nombre, categoria,
                valor, "hojas", oid, calidad="OBSERVADO", observed_at=fecha,
            )
        connection.commit()

    return {"perfil": perfil["nombre"], "guardadas": len(lecturas)}


async def registrar_perfiles_impresoras():
    """Lee, para las impresoras ONLINE con perfil, el contador general y la produccion."""
    perfiles = cargar_perfiles()
    if not perfiles:
        return

    with closing(get_connection()) as connection:
        equipos = [
            (fila["id"], fila["ip"]) for fila in connection.execute(
                "SELECT id, ip FROM printers WHERE estado = 'ONLINE'"
            ).fetchall()
        ]

    semaforo = asyncio.Semaphore(MAX_CONCURRENTES)
    resultados = []

    async def leer(printer_id, ip):
        async with semaforo:
            try:
                resultado = await leer_equipo(printer_id, ip, perfiles)
                if resultado:
                    resultados.append(resultado)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                print(f"[PERFILES] Error en {ip}: {error}")

    await asyncio.gather(*[leer(i, ip) for i, ip in equipos])

    con_datos = sum(1 for r in resultados if r["guardadas"] > 0)
    print(
        f"[PERFILES] Lectura finalizada: {con_datos} equipo(s) con perfil "
        f"de {len(equipos)} ONLINE."
    )
