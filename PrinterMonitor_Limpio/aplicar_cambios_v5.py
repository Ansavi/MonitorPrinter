# -*- coding: utf-8 -*-
"""
Paso 2: el dashboard lee contadores y suministros desde la BD.

Los endpoints
    GET /api/impresoras/{id}/contadores
    GET /api/impresoras/{id}/suministros
ahora responden con lo que el colector (monitor) ya guardo en SQLite, con el
MISMO formato de siempre (el dashboard no necesita cambios). Cada respuesta
agrega: fuente, observado_en, antiguedad_segundos y desactualizado.

Para forzar una consulta SNMP directa (diagnostico) se mantiene el modo
anterior con  ?en_vivo=true  (ej. /api/impresoras/17/contadores?en_vivo=true).

Requiere aplicar_cambios_v2.py y aplicar_cambios_v4.py (el colector que
guarda toner y suministros).

Uso, dentro de la carpeta PrinterMonitor_Limpio:
    python aplicar_cambios_v5.py
Es todo-o-nada y deja copia .bak5 del archivo modificado.
"""
import shutil
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent

IMPORTS_VIEJO = "from app.services.supplies_service import consultar_suministros\n"
IMPORTS_NUEVO = (
    "from app.services.supplies_service import consultar_suministros\n"
    "from app.services.supplies_service import (\n"
    "    CLASES_CONSUMIBLE,\n"
    "    TIPOS_CONSUMIBLE,\n"
    "    UNIDADES_SNMP,\n"
    ")\n"
    "from app.services.snmp_service import OID_MARKER_LIFE_COUNT, ordenar_indices\n"
)

HELPERS = r'''# ----------------------------------------------------------------------
# Lectura desde la BD (el colector/monitor escribe, el dashboard solo lee)
# ----------------------------------------------------------------------
UMBRAL_CONTADORES_SEGUNDOS = 15 * 60   # el monitor lee contadores cada 5 min
UMBRAL_SUMINISTROS_SEGUNDOS = 25 * 60  # el monitor lee suministros cada 10 min


def _antiguedad_segundos(fecha_texto):
    try:
        fecha = datetime.fromisoformat(str(fecha_texto))
    except (TypeError, ValueError):
        return None

    if fecha.tzinfo is None:
        fecha = fecha.astimezone()

    return max(0, int((datetime.now(fecha.tzinfo) - fecha).total_seconds()))


def _entero_si_corresponde(valor):
    if valor is None:
        return None
    try:
        return int(valor) if float(valor).is_integer() else valor
    except (TypeError, ValueError):
        return valor


def leer_contadores_desde_bd(printer_id, printer):
    """
    Contadores guardados por el monitor, con el mismo formato que devuelve
    consultar_contadores() (SNMP en vivo).
    """
    with closing(get_connection()) as connection:
        estado = connection.execute(
            "SELECT estado FROM printers WHERE id = ?",
            (printer_id,),
        ).fetchone()

        filas = connection.execute(
            """
            SELECT metric_key, value_numeric, unit, source_oid, observed_at
            FROM printer_metrics
            WHERE printer_id = ?
              AND metric_key LIKE 'marker_life_count_%'
              AND value_numeric IS NOT NULL
            ORDER BY observed_at DESC, metric_key DESC, value_numeric DESC
            """,
            (printer_id,),
        ).fetchall()

    # Una sola lectura por marcador (la mas reciente): hay claves antiguas
    # duplicadas con el mismo OID.
    vistos = {}
    for fila in filas:
        clave = fila["source_oid"] or fila["metric_key"]
        if clave not in vistos:
            vistos[clave] = fila

    prefijo = OID_MARKER_LIFE_COUNT + "."
    detalles = []
    for clave, fila in vistos.items():
        oid = fila["source_oid"] or ""
        if oid.startswith(prefijo):
            indice = oid[len(prefijo):]
        else:
            indice = (
                fila["metric_key"]
                .replace("marker_life_count_", "")
                .replace("_", ".")
            )

        detalles.append({
            "indice": indice,
            "contador": _entero_si_corresponde(fila["value_numeric"]),
            "unidad_codigo": None,
            "unidad": fila["unit"] or "unidades",
            "origen": "Base de datos",
            "oid_contador": oid or None,
            "oid_unidad": None,
            "observado_en": fila["observed_at"],
        })

    detalles.sort(key=lambda item: ordenar_indices(item["indice"]))

    ultima = max((f["observed_at"] for f in vistos.values()), default=None)
    antiguedad = _antiguedad_segundos(ultima) if ultima else None

    base = {
        "ip": printer["ip"],
        "marca": printer["marca"],
        "modelo": printer["modelo"],
        "metodo": "Base de datos (colector SNMP)",
        "fuente": "BD",
        "observado_en": ultima,
        "antiguedad_segundos": antiguedad,
        "desactualizado": (
            antiguedad is None or antiguedad > UMBRAL_CONTADORES_SEGUNDOS
        ),
        "errores": [],
    }

    if not detalles:
        return {
            **base,
            "exito": False,
            "contador_general": None,
            "unidad_contador_general": None,
            "cantidad_contadores_detectados": 0,
            "detalle_contadores": [],
            "error": (
                "Aún no hay contadores guardados en la base de datos; "
                "el monitor los registrará en su próximo ciclo."
            ),
        }

    contador_general = None
    unidad_general = None
    indice_principal = None
    if len(detalles) == 1:
        contador_general = detalles[0]["contador"]
        unidad_general = detalles[0]["unidad"]
        indice_principal = detalles[0]["indice"]

    equipo_online = bool(estado) and estado["estado"] == "ONLINE"

    return {
        **base,
        "exito": equipo_online,
        "contador_general": contador_general,
        "unidad_contador_general": unidad_general,
        "indice_contador": indice_principal,
        "cantidad_contadores_detectados": len(detalles),
        "detalle_contadores": detalles,
        "error": (
            None if equipo_online
            else "Sin respuesta SNMP; se muestran los últimos valores guardados."
        ),
        "observacion": (
            "Contador general identificado."
            if len(detalles) == 1
            else "Se detectaron varios marcadores. "
                 "Se conservan sus contadores por separado."
        ),
    }


def leer_suministros_desde_bd(printer_id, printer):
    """
    Suministros guardados por el monitor, con el mismo formato que devuelve
    consultar_suministros() (SNMP en vivo).
    """
    with closing(get_connection()) as connection:
        filas = connection.execute(
            """
            SELECT device_index, supply_index, name, class_code, type_code,
                   unit_code, level, max_capacity, percentage, observed_at
            FROM printer_supplies
            WHERE printer_id = ?
            ORDER BY device_index, supply_index
            """,
            (printer_id,),
        ).fetchall()

    ultima = max((f["observed_at"] for f in filas), default=None)
    antiguedad = _antiguedad_segundos(ultima) if ultima else None

    base = {
        "ip": printer["ip"],
        "marca": printer["marca"],
        "modelo": printer["modelo"],
        "fuente": "BD",
        "observado_en": ultima,
        "antiguedad_segundos": antiguedad,
        "desactualizado": (
            antiguedad is None or antiguedad > UMBRAL_SUMINISTROS_SEGUNDOS
        ),
    }

    suministros = []
    incompletos = 0

    for fila in filas:
        nombre = fila["name"]
        if not nombre:
            continue

        nivel = _entero_si_corresponde(fila["level"])
        capacidad = _entero_si_corresponde(fila["max_capacity"])
        clase = fila["class_code"]
        tipo = fila["type_code"]
        unidad = fila["unit_code"]

        faltantes = [
            campo
            for campo, valor in (
                ("nombre", nombre),
                ("clase", clase),
                ("unidad_snmp", unidad),
                ("capacidad_maxima", capacidad),
                ("nivel", nivel),
            )
            if valor is None or valor == ""
        ]
        if capacidad is not None and capacidad <= 0 \
                and "capacidad_maxima" not in faltantes:
            faltantes.append("capacidad_maxima")
        if nivel is not None and nivel < 0 and "nivel" not in faltantes:
            faltantes.append("nivel")

        if faltantes:
            incompletos += 1
            porcentaje = None
        else:
            porcentaje = _entero_si_corresponde(fila["percentage"])
            if porcentaje is None:
                porcentaje = min(100, round((nivel / capacidad) * 100))

        suministros.append({
            "indice_dispositivo": fila["device_index"],
            "indice": fila["supply_index"],
            "nombre": nombre,
            "clase": clase,
            "clase_descripcion": CLASES_CONSUMIBLE.get(
                clase,
                f"clase_{clase}" if clase is not None else "desconocido",
            ),
            "tipo_snmp": tipo,
            "tipo_consumible": TIPOS_CONSUMIBLE.get(
                tipo,
                f"tipo_{tipo}" if tipo is not None else "desconocido",
            ),
            "unidad_snmp": unidad,
            "unidad_descripcion": UNIDADES_SNMP.get(
                unidad,
                f"unidad_{unidad}" if unidad is not None else "desconocida",
            ),
            "nivel": nivel,
            "capacidad_maxima": capacidad,
            "porcentaje": porcentaje,
            "tipo_porcentaje": "nivel_reportado",
            "interpretacion_porcentaje": "nivel_reportado_sobre_capacidad",
            "lectura_completa": not faltantes,
            "campos_faltantes": faltantes,
        })

    if not suministros:
        return {
            **base,
            "exito": False,
            "estado_compatibilidad": "SIN_DATOS_EN_BD",
            "cantidad": 0,
            "suministros": [],
            "error": (
                "Aún no hay suministros guardados en la base de datos; "
                "el monitor los registrará en su próximo ciclo."
            ),
        }

    return {
        **base,
        "exito": True,
        "estado_compatibilidad": "PARCIAL" if incompletos else "COMPATIBLE",
        "cantidad": len(suministros),
        "cantidad_validos": len(suministros) - incompletos,
        "cantidad_incompletos": incompletos,
        "suministros": suministros,
        "error": None,
    }


'''

CONT_FIRMA_VIEJA = (
    '@router.get("/{printer_id}/contadores")\n'
    "async def obtener_contadores(printer_id: int):\n"
)
CONT_FIRMA_NUEVA = (
    '@router.get("/{printer_id}/contadores")\n'
    "async def obtener_contadores(printer_id: int, en_vivo: bool = False):\n"
)

CONT_RAMA_VIEJA = (
    "    resultado, produccion = await asyncio.gather(\n"
    "        consultar_contadores(\n"
)
CONT_RAMA_NUEVA = (
    "    if not en_vivo:\n"
    "        return {\n"
    '            "impresora": dict(printer),\n'
    '            "contadores": leer_contadores_desde_bd(printer_id, printer),\n'
    "        }\n"
    "\n"
) + CONT_RAMA_VIEJA

SUM_FIRMA_VIEJA = (
    '@router.get("/{printer_id}/suministros")\n'
    "async def obtener_suministros(printer_id: int):\n"
)
SUM_FIRMA_NUEVA = (
    '@router.get("/{printer_id}/suministros")\n'
    "async def obtener_suministros(printer_id: int, en_vivo: bool = False):\n"
)

SUM_RAMA_VIEJA = (
    "    resultado = await consultar_suministros(\n"
    '        printer["ip"],\n'
)
SUM_RAMA_NUEVA = (
    "    if not en_vivo:\n"
    "        return {\n"
    '            "impresora": dict(printer),\n'
    '            "suministros": leer_suministros_desde_bd(printer_id, printer),\n'
    "        }\n"
    "\n"
) + SUM_RAMA_VIEJA

CAMBIOS = {
    "app/routers/impresoras.py": [
        (IMPORTS_VIEJO, IMPORTS_NUEVO),
        (CONT_FIRMA_VIEJA, HELPERS + CONT_FIRMA_NUEVA),
        (CONT_RAMA_VIEJA, CONT_RAMA_NUEVA),
        (SUM_FIRMA_VIEJA, SUM_FIRMA_NUEVA),
        (SUM_RAMA_VIEJA, SUM_RAMA_NUEVA),
    ],
}

YA_APLICADO = {
    "app/routers/impresoras.py": "def leer_contadores_desde_bd",
}


def main():
    nuevos = {}
    for ruta, ediciones in CAMBIOS.items():
        archivo = RAIZ / ruta
        if not archivo.exists():
            sys.exit(f"ERROR: no existe {archivo}. Ejecuta el script dentro de PrinterMonitor_Limpio.")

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

    for ruta, texto in nuevos.items():
        archivo = RAIZ / ruta
        shutil.copy2(archivo, str(archivo) + ".bak5")
        archivo.write_bytes(texto.encode("utf-8"))
        print(f"OK: {ruta}  (copia: {ruta}.bak5)")

    print("Listo. Reinicia el sistema.")


if __name__ == "__main__":
    main()
