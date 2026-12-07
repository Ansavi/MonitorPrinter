# -*- coding: utf-8 -*-
"""
Perfiles de contadores por fabricante (Kyocera primero).

Requiere aplicar_cambios_v2.py, v4 y v5.

Que hace:
  1. Crea app/services/perfiles_service.py: lee perfiles de contadores desde
     data/perfiles_contadores.json (un DATO, no codigo) y guarda, para cada
     impresora con perfil, el contador general y las copias/impresiones.
  2. Crea data/perfiles_contadores.json (si no existe) con el perfil
     "Kyocera TASKalfa monocromo", validado con el panel de 2 equipos.
     Para agregar otra marca solo se agrega un perfil a ese archivo.
  3. monitor_service.py: el monitor aplica los perfiles cada 5 minutos.
  4. impresoras.py: el dashboard muestra el contador general del perfil
     en lugar del estandar (en Kyocera el estandar da ~5 % de mas).

Uso, dentro de la carpeta PrinterMonitor_Limpio:
    python aplicar_cambios_v9.py
Es todo-o-nada y deja copia .bak9 de los archivos que modifica.
"""
import shutil
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent

MODULO_PERFILES = r'''"""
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


async def detectar_perfil(ip, perfiles):
    """Devuelve (perfil o None, definitivo). Un error de red no es definitivo."""
    definitivo = True
    for perfil in perfiles:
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
'''

ARCHIVO_PERFILES = r'''{
  "version": 1,
  "descripcion": "Perfiles de contadores. Un equipo usa el primer perfil cuyo OID 'detectar' responda con un numero y cumpla 'requisitos', sin importar la marca. Para una marca nueva se agrega un perfil; no se programa. Los cambios se toman sin reiniciar el sistema.",
  "perfiles": [
    {
      "nombre": "Kyocera TASKalfa monocromo",
      "validado_con": "TASKalfa 7003i (10.65.170.107 y 10.65.170.95): copias, impresiones y total coinciden con el contador del panel, 04-12-2026",
      "detectar": "1.3.6.1.4.1.1347.43.10.1.1.12.1.1",
      "requisitos": { "colorantes_max": 1 },
      "contador_general": "1.3.6.1.4.1.1347.43.10.1.1.12.1.1",
      "produccion": {
        "impresiones_bn": ["1.3.6.1.4.1.1347.42.3.1.1.1.1.1"],
        "copias_bn": ["1.3.6.1.4.1.1347.42.3.1.1.1.1.2"]
      }
    }
  ]
}
'''

PERFIL_VIEJO = (
    "        filas = connection.execute(\n"
    "            \"\"\"\n"
    "            SELECT metric_key, value_numeric, unit, source_oid, observed_at\n"
    "            FROM printer_metrics\n"
    "            WHERE printer_id = ?\n"
    "              AND metric_key LIKE 'marker_life_count_%'\n"
)
PERFIL_NUEVO = (
    "        # Contador general del perfil del fabricante (si el equipo tiene uno).\n"
    "        perfil = connection.execute(\n"
    "            \"\"\"\n"
    "            SELECT value_numeric, unit, source_oid, observed_at\n"
    "            FROM printer_metrics\n"
    "            WHERE printer_id = ?\n"
    "              AND metric_key = 'contador_general_perfil'\n"
    "              AND value_numeric IS NOT NULL\n"
    "            ORDER BY observed_at DESC\n"
    "            LIMIT 1\n"
    "            \"\"\",\n"
    "            (printer_id,),\n"
    "        ).fetchone()\n"
    "\n"
) + PERFIL_VIEJO

ORDEN_VIEJO = '    detalles.sort(key=lambda item: ordenar_indices(item["indice"]))\n'
ORDEN_NUEVO = ORDEN_VIEJO + (
    "\n"
    "    # Si el equipo tiene perfil de fabricante, su contador general (validado\n"
    "    # contra el panel del equipo) reemplaza al estandar, que en algunos\n"
    "    # fabricantes cuenta de mas.\n"
    "    if perfil:\n"
    "        detalles = [{\n"
    '            "indice": "1",\n'
    '            "contador": _entero_si_corresponde(perfil["value_numeric"]),\n'
    '            "unidad_codigo": None,\n'
    '            "unidad": perfil["unit"] or "hojas",\n'
    '            "origen": "Perfil del fabricante",\n'
    '            "oid_contador": perfil["source_oid"],\n'
    '            "oid_unidad": None,\n'
    '            "observado_en": perfil["observed_at"],\n'
    "        }]\n"
    '        vistos = {perfil["source_oid"] or "perfil": perfil}\n'
)

CAMBIOS = {
    "app/routers/impresoras.py": [
        (PERFIL_VIEJO, PERFIL_NUEVO),
        (ORDEN_VIEJO, ORDEN_NUEVO),
    ],
    "app/services/monitor_service.py": [
        (
            "    registrar_suministros,\n)\n",
            "    registrar_suministros,\n)\n"
            "from app.services.perfiles_service import registrar_perfiles_impresoras\n",
        ),
        (
            "                await registrar_contadores_impresoras()\n",
            "                await registrar_contadores_impresoras()\n"
            "                await registrar_perfiles_impresoras()\n",
        ),
    ],
}

YA_APLICADO = {
    "app/routers/impresoras.py": "contador_general_perfil",
    "app/services/monitor_service.py": "registrar_perfiles_impresoras",
}


def main():
    monitor = RAIZ / "app/services/monitor_service.py"
    router = RAIZ / "app/routers/impresoras.py"
    if (not monitor.exists() or not router.exists()
            or "registrar_suministros" not in monitor.read_text(encoding="utf-8")
            or "def leer_contadores_desde_bd" not in router.read_text(encoding="utf-8")):
        sys.exit(
            "ERROR: primero aplica aplicar_cambios_v2.py, v4 y v5. "
            "No se modificó ningún archivo."
        )

    nuevos = {}
    for ruta, ediciones in CAMBIOS.items():
        archivo = RAIZ / ruta
        crudo = archivo.read_bytes().decode("utf-8")
        usa_crlf = "\r\n" in crudo
        texto = crudo.replace("\r\n", "\n")

        if YA_APLICADO[ruta] in texto:
            print(f"OMITIDO (ya aplicado): {ruta}")
            continue

        for viejo, nuevo in ediciones:
            repeticiones = texto.count(viejo)
            if repeticiones != 1:
                sys.exit(
                    f"ERROR en {ruta}: se esperaba 1 coincidencia y hay {repeticiones} para:\n"
                    f"{viejo[:120]!r}\nNo se modificó ningún archivo."
                )
            texto = texto.replace(viejo, nuevo, 1)

        if usa_crlf:
            texto = texto.replace("\n", "\r\n")
        nuevos[ruta] = texto

    # archivos nuevos
    modulo = RAIZ / "app/services/perfiles_service.py"
    perfiles = RAIZ / "data/perfiles_contadores.json"
    perfiles.parent.mkdir(parents=True, exist_ok=True)

    for ruta, texto in nuevos.items():
        archivo = RAIZ / ruta
        shutil.copy2(archivo, str(archivo) + ".bak9")
        archivo.write_bytes(texto.encode("utf-8"))
        print(f"OK: {ruta}  (copia: {ruta}.bak9)")

    if modulo.exists() and modulo.read_text(encoding="utf-8") == MODULO_PERFILES:
        print("OMITIDO (sin cambios): app/services/perfiles_service.py")
    else:
        if modulo.exists():
            shutil.copy2(modulo, str(modulo) + ".bak9")
        modulo.write_text(MODULO_PERFILES, encoding="utf-8")
        print("OK: app/services/perfiles_service.py")

    if perfiles.exists():
        print("OMITIDO: data/perfiles_contadores.json ya existe (no se sobrescribe)")
    else:
        perfiles.write_text(ARCHIVO_PERFILES, encoding="utf-8")
        print("OK: data/perfiles_contadores.json (nuevo)")

    print("Listo. Reinicia el sistema (detener e iniciar de nuevo).")


if __name__ == "__main__":
    main()
