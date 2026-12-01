# -*- coding: utf-8 -*-
"""
Paso 1 (colector): lectura automatica de toner y suministros.

Requiere haber aplicado antes aplicar_cambios_v2.py.

  1. discovery_service.py: registrar_suministros(printer_id), lectura ligera
     de la tabla estandar Printer-MIB (prtMarkerSupplies), valida para
     cualquier marca. No guarda objetos crudos de descubrimiento.
  2. discovery_interpreter.py:
       - interpretar_suministros_directo(): guarda en printer_supplies.
       - el historial de suministros ahora solo guarda una fila cuando el
         nivel cambia o pasa 1 hora (evita crecimiento con lecturas frecuentes).
  3. monitor_service.py: el monitor lee toner/suministros cada 10 minutos
     de las impresoras ONLINE y lo guarda en la BD.

Uso, dentro de la carpeta PrinterMonitor_Limpio:
    python aplicar_cambios_v4.py
Es todo-o-nada y deja copia .bak4 de cada archivo modificado.
"""
import shutil
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent
CAMBIOS = {}

# ---------------------------------------------------------- discovery_service
FUNC_SUMINISTROS = r'''OID_TABLA_SUMINISTROS = "1.3.6.1.2.1.43.11.1.1"


async def registrar_suministros(printer_id):
    """
    Lectura ligera de toner y suministros con la tabla estandar Printer-MIB
    (prtMarkerSupplies). Es independiente de la marca del equipo.

    Guarda el nivel actual y el historial de suministros, pero no guarda
    objetos crudos de descubrimiento, para no hacer crecer la base de datos.
    """
    impresora = obtener_impresora(printer_id)

    resultado = await snmp_walk(impresora["ip"], OID_TABLA_SUMINISTROS)
    datos = resultado.get("datos") or []
    if not resultado.get("exito") or not datos:
        return {
            "exito": False,
            "printer_id": printer_id,
            "motivo": resultado.get("error") or "SIN_TABLA_DE_SUMINISTROS",
        }

    objetos = [
        {"oid": dato["oid"], "value_text": dato["valor"]}
        for dato in datos
    ]

    from app.services.discovery_interpreter import (
        interpretar_suministros_directo,
    )
    return interpretar_suministros_directo(printer_id, objetos)


'''

ANCLA_DISCOVERY = (
    "# ============================================================\n"
    "# DESCUBRIMIENTO DE TODAS LAS IMPRESORAS\n"
    "# ============================================================\n"
)

CAMBIOS["app/services/discovery_service.py"] = [
    (ANCLA_DISCOVERY, FUNC_SUMINISTROS + ANCLA_DISCOVERY),
]

# ------------------------------------------------------- discovery_interpreter
HELPER_HISTORIAL = r'''def _debe_guardar_historial_suministro(
    connection,
    printer_id,
    indice_dispositivo,
    indice_suministro,
    nivel,
    porcentaje,
    fecha,
):
    """
    Guarda historial solo si el nivel cambio o paso al menos 1 hora desde la
    ultima muestra guardada. Evita crecimiento innecesario con lecturas
    frecuentes (el toner cambia lentamente).
    """
    from datetime import timedelta

    ultimo = connection.execute(
        """
        SELECT level, percentage, recorded_at
        FROM printer_supplies_history
        WHERE printer_id = ?
          AND device_index = ?
          AND supply_index = ?
        ORDER BY recorded_at DESC
        LIMIT 1
        """,
        (printer_id, indice_dispositivo, indice_suministro),
    ).fetchone()

    if not ultimo:
        return True
    if ultimo["recorded_at"] == fecha:
        return False
    if ultimo["level"] != nivel or ultimo["percentage"] != porcentaje:
        return True

    try:
        transcurrido = (
            datetime.fromisoformat(fecha)
            - datetime.fromisoformat(ultimo["recorded_at"])
        )
    except (TypeError, ValueError):
        return True

    return transcurrido >= timedelta(hours=1)


'''

FIRMA_CONSUMIBLES = (
    "def interpretar_consumibles(\n"
    "    connection,\n"
    "    printer_id,\n"
    "    objetos,\n"
    "    fecha,\n"
    "):"
)

HISTORIAL_VIEJO = '''        existe_historial = connection.execute(
            """
            SELECT 1
            FROM printer_supplies_history
            WHERE printer_id = ?
              AND device_index = ?
              AND supply_index = ?
              AND recorded_at = ?
            LIMIT 1
            """,
            (
                printer_id,
                indice_dispositivo,
                indice_suministro,
                fecha,
            ),
        ).fetchone()

        if not existe_historial:
'''

HISTORIAL_NUEVO = '''        existe_historial = not _debe_guardar_historial_suministro(
            connection,
            printer_id,
            indice_dispositivo,
            indice_suministro,
            nivel,
            porcentaje,
            fecha,
        )

        if not existe_historial:
'''

FUNC_DIRECTA = r'''def interpretar_suministros_directo(printer_id, objetos):
    """
    Interpreta solo la tabla de consumibles a partir de una lectura ligera
    (sin guardar objetos crudos de descubrimiento).
    """
    with get_connection() as connection:
        resumen = interpretar_consumibles(
            connection, printer_id, objetos, ahora()
        )
        connection.commit()

    return {
        "exito": resumen["detectados"] > 0,
        "printer_id": printer_id,
        "consumibles_interpretados": resumen["detectados"],
        "consumibles_incompletos": resumen["incompletos"],
    }


'''

FIRMA_COLORANTES = "def interpretar_colorantes(connection, printer_id, objetos):"

CAMBIOS["app/services/discovery_interpreter.py"] = [
    (FIRMA_CONSUMIBLES, HELPER_HISTORIAL + FIRMA_CONSUMIBLES),
    (HISTORIAL_VIEJO, HISTORIAL_NUEVO),
    (FIRMA_COLORANTES, FUNC_DIRECTA + FIRMA_COLORANTES),
]

# ------------------------------------------------------------ monitor_service
FUNC_MONITOR = r'''async def registrar_suministros_impresoras():
    """
    Lee toner y suministros (tabla estandar, cualquier marca) de las
    impresoras ONLINE y los guarda en la BD. El dashboard solo lee la BD.
    """
    with closing(get_connection()) as connection:
        ids = [
            fila["id"] for fila in connection.execute(
                "SELECT id FROM printers WHERE estado = 'ONLINE'"
            ).fetchall()
        ]

    semaforo = asyncio.Semaphore(MAX_CONCURRENTES)
    resultados = []

    async def leer(printer_id):
        async with semaforo:
            try:
                resultados.append(await registrar_suministros(printer_id))
            except asyncio.CancelledError:
                raise
            except Exception as error:
                print(f"[SUMINISTROS] Error en impresora {printer_id}: {error}")

    await asyncio.gather(*[leer(i) for i in ids])

    con_datos = sum(1 for r in resultados if r and r.get("exito"))
    print(
        f"[SUMINISTROS] Lectura finalizada: {con_datos} de "
        f"{len(ids)} impresoras ONLINE con datos."
    )


'''

CAMBIOS["app/services/monitor_service.py"] = [
    (
        "    descubrir_impresora,\n"
        "    registrar_contadores_produccion,\n"
        ")\n",
        "    descubrir_impresora,\n"
        "    registrar_contadores_produccion,\n"
        "    registrar_suministros,\n"
        ")\n",
    ),
    (
        "INTERVALO_PRODUCCION = 900  # 15 minutos: copias/impresiones B/N y color\n",
        "INTERVALO_PRODUCCION = 900  # 15 minutos: copias/impresiones B/N y color\n"
        "INTERVALO_SUMINISTROS = 600  # 10 minutos: toner y suministros\n",
    ),
    (
        "async def descubrir_impresoras_vencidas():",
        FUNC_MONITOR + "async def descubrir_impresoras_vencidas():",
    ),
    (
        "    siguiente_lectura_produccion = 0\n",
        "    siguiente_lectura_produccion = 0\n"
        "    siguiente_lectura_suministros = 0\n",
    ),
    (
        "                siguiente_lectura_produccion = (\n"
        "                    asyncio.get_running_loop().time()\n"
        "                    + INTERVALO_PRODUCCION\n"
        "                )\n",
        "                siguiente_lectura_produccion = (\n"
        "                    asyncio.get_running_loop().time()\n"
        "                    + INTERVALO_PRODUCCION\n"
        "                )\n"
        "\n"
        "            if ahora >= siguiente_lectura_suministros:\n"
        "                await registrar_suministros_impresoras()\n"
        "\n"
        "                siguiente_lectura_suministros = (\n"
        "                    asyncio.get_running_loop().time()\n"
        "                    + INTERVALO_SUMINISTROS\n"
        "                )\n",
    ),
]

YA_APLICADO = {
    "app/services/discovery_service.py": "async def registrar_suministros",
    "app/services/discovery_interpreter.py": "def interpretar_suministros_directo",
    "app/services/monitor_service.py": "registrar_suministros_impresoras",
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
                    f"{viejo[:120]!r}\n"
                    "Revisa que aplicar_cambios_v2.py ya se haya ejecutado. "
                    "No se modificó ningún archivo."
                )
            texto = texto.replace(viejo, nuevo, 1)

        if usa_crlf:
            texto = texto.replace("\n", "\r\n")
        nuevos[ruta] = texto

    for ruta, texto in nuevos.items():
        archivo = RAIZ / ruta
        shutil.copy2(archivo, str(archivo) + ".bak4")
        archivo.write_bytes(texto.encode("utf-8"))
        print(f"OK: {ruta}  (copia: {ruta}.bak4)")

    print("Listo. Reinicia el sistema.")


if __name__ == "__main__":
    main()
