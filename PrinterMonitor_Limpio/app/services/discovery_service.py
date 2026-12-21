
import asyncio
import json
from datetime import datetime, timedelta, timezone

from app.database import get_connection
from app.services.snmp_table_service import snmp_walk
from app.services.snmp_service import snmp_get


# ============================================================
# CONFIGURACION DEL DESCUBRIMIENTO
# ============================================================

MAX_CONCURRENTES_DESCUBRIMIENTO = 3
ZONA_HORARIA_PERU = timezone(timedelta(hours=-5), name="PET")

# Cada rama se consulta de forma independiente.
# Se excluyen deliberadamente sysContact y sysLocation,
# porque pueden contener datos personales o internos.

RAMAS_DESCUBRIMIENTO = [
    {
        "nombre": "System-MIB",
        "oid": "1.3.6.1.2.1.1.1",
    },
    {
        "nombre": "System-MIB",
        "oid": "1.3.6.1.2.1.1.2",
    },
    {
        "nombre": "System-MIB",
        "oid": "1.3.6.1.2.1.1.3",
    },
    {
        "nombre": "System-MIB",
        "oid": "1.3.6.1.2.1.1.5",
    },
    {
        "nombre": "Printer-MIB",
        "oid": "1.3.6.1.2.1.43.8.2.1",
    },
    {
        "nombre": "Printer-MIB",
        "oid": "1.3.6.1.2.1.43.9.2.1",
    },
    {
        "nombre": "Printer-MIB",
        "oid": "1.3.6.1.2.1.43.10.2.1",
    },
    {
        "nombre": "Printer-MIB",
        "oid": "1.3.6.1.2.1.43.11.1.1",
    },
    {
        "nombre": "Printer-MIB",
        "oid": "1.3.6.1.2.1.43.12.1.1",
    },
    {
        "nombre": "IF-MIB",
        "oid": "1.3.6.1.2.1.2.2.1",
    },
    # SONDA: contadores estándar PWG (Imaging Counter MIB, PWG 5106.3).
    # Distingue copia/impresión y monocromo/color sin depender de la marca,
    # pero cada fabricante decide si lo implementa. Solo se recolecta;
    # aún no se interpreta hasta validar qué equipos responden.
    {
        "nombre": "PWG-Counter-MIB",
        "oid": "1.3.6.1.4.1.2699.1",
    },
]


# Contadores de fabricante conocidos. Se consultan solo cuando la marca
# identificada coincide; no se atribuyen estos OID a otros fabricantes.
RICOH_PRODUCTION_OIDS = {
    "copias_bn": "1.3.6.1.4.1.367.3.2.1.2.19.5.1.9.3",
    "copias_bn_especial": "1.3.6.1.4.1.367.3.2.1.2.19.5.1.9.4",
    "copias_color": "1.3.6.1.4.1.367.3.2.1.2.19.5.1.9.5",
    "impresiones_bn": "1.3.6.1.4.1.367.3.2.1.2.19.5.1.9.9",
    "impresiones_bn_especial": "1.3.6.1.4.1.367.3.2.1.2.19.5.1.9.10",
    "impresiones_color": "1.3.6.1.4.1.367.3.2.1.2.19.5.1.9.11",
}

LEXMARK_PRODUCTION_OIDS = {
    "total_hojas": "1.3.6.1.4.1.641.6.4.2.1.1.4.1.2",
    "total_lados": "1.3.6.1.4.1.641.6.4.2.1.1.4.1.3",
    "total_bn_lados": "1.3.6.1.4.1.641.6.4.2.1.1.4.1.5",
    "impresiones_total_hojas": "1.3.6.1.4.1.641.6.4.2.1.1.4.1.9",
    "impresiones_bn_lados": "1.3.6.1.4.1.641.6.4.2.1.1.4.1.10",
}

def normalizar_marca(valor):
    return str(valor or "").strip().lower()

def ramas_para_impresora(impresora):
    ramas = list(RAMAS_DESCUBRIMIENTO)
    marca = normalizar_marca(impresora.get("marca"))
    adicionales = []
    if "ricoh" in marca:
        adicionales = [
            {"nombre": "RICOH-Production-MIB", "oid": oid}
            for oid in RICOH_PRODUCTION_OIDS.values()
        ]
    elif "lexmark" in marca:
        adicionales = [
            {"nombre": "LEXMARK-Production-MIB", "oid": oid}
            for oid in LEXMARK_PRODUCTION_OIDS.values()
        ]
    ramas.extend(adicionales)
    return ramas


# ============================================================
# UTILIDADES
# ============================================================

def fecha_actual():
    return datetime.now(ZONA_HORARIA_PERU).isoformat(
        timespec="seconds"
    )


def obtener_impresora(printer_id):
    with get_connection() as connection:
        fila = connection.execute(
            """
            SELECT id, ip, nombre, marca, modelo
            FROM printers
            WHERE id = ?
            """,
            (printer_id,),
        ).fetchone()

    if not fila:
        raise ValueError(
            f"No existe una impresora con ID {printer_id}."
        )

    return dict(fila)


def identificar_tipo_valor(valor):
    """
    snmp_walk devuelve el valor convertido a texto.
    Por tanto, se registra como representacion textual,
    sin afirmar que conocemos el tipo ASN.1 original.
    """

    return "SNMP_RENDERED_TEXT"


def crear_ejecucion(printer_id):
    with get_connection() as connection:
        cursor = connection.execute(
            """
            INSERT INTO printer_discovery_runs (
                printer_id,
                status,
                methods_json,
                objects_found
            )
            VALUES (?, 'PENDIENTE', ?, 0)
            """,
            (
                printer_id,
                json.dumps(
                    ["SNMP_BULK_WALK"],
                    ensure_ascii=False,
                ),
            ),
        )

        connection.commit()
        return cursor.lastrowid


def guardar_objetos(
    printer_id,
    discovery_run_id,
    mib_module,
    datos,
):
    if not datos:
        return 0

    fecha = fecha_actual()

    registros = []

    for elemento in datos:
        oid = elemento.get("oid")
        valor = elemento.get("valor")

        if not oid:
            continue

        registros.append(
            (
                printer_id,
                discovery_run_id,
                oid,
                str(valor) if valor is not None else None,
                identificar_tipo_valor(valor),
                mib_module,
                "SNMP",
                fecha,
            )
        )

    if not registros:
        return 0

    with get_connection() as connection:
        connection.executemany(
            """
            INSERT OR IGNORE INTO printer_discovery_objects (
                printer_id,
                discovery_run_id,
                oid,
                value_text,
                value_type,
                mib_module,
                source,
                observed_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            registros,
        )

        connection.commit()

    return len(registros)


def finalizar_ejecucion(
    discovery_run_id,
    status,
    objects_found,
    error_summary=None,
):
    with get_connection() as connection:
        connection.execute(
            """
            UPDATE printer_discovery_runs
            SET completed_at = ?,
                status = ?,
                objects_found = ?,
                error_summary = ?
            WHERE id = ?
            """,
            (
                fecha_actual(),
                status,
                objects_found,
                error_summary,
                discovery_run_id,
            ),
        )

        connection.commit()


# ============================================================
# DESCUBRIMIENTO DE UNA RAMA
# ============================================================

async def consultar_rama(ip, rama):
    # Los OID de contadores de fabricante son hojas concretas, por lo que
    # se consultan con GET exacto. Las ramas MIB se recorren con WALK.
    if rama["nombre"] in ("RICOH-Production-MIB", "LEXMARK-Production-MIB"):
        resultado = await snmp_get(ip, rama["oid"])
        valores = list((resultado.get("datos") or {}).values())
        datos = (
            [{"oid": rama["oid"], "valor": valores[0]}]
            if resultado.get("exito") and valores
            else []
        )
    else:
        resultado = await snmp_walk(ip, rama["oid"])
        datos = resultado.get("datos", [])

    return {
        "modulo": rama["nombre"],
        "oid_base": rama["oid"],
        "exito": bool(resultado.get("exito")),
        "datos": datos,
        "error": resultado.get("error"),
    }


# ============================================================
# DESCUBRIMIENTO DE UNA IMPRESORA
# ============================================================

async def descubrir_impresora(printer_id):
    """
    Ejecuta un descubrimiento SNMP controlado.

    No modifica:
    - Estado ONLINE/OFFLINE.
    - Contadores existentes.
    - Consumibles existentes.
    - Datos de identificacion del inventario.

    Guarda los objetos encontrados y el resultado
    de cada ejecucion en las tablas de descubrimiento.
    """

    impresora = obtener_impresora(printer_id)

    ip = impresora["ip"]
    ramas_descubrimiento = ramas_para_impresora(impresora)

    discovery_run_id = crear_ejecucion(printer_id)

    resultados = []
    errores = []
    objetos_guardados = 0

    semaforo = asyncio.Semaphore(
        MAX_CONCURRENTES_DESCUBRIMIENTO
    )

    async def consultar_limitado(rama):
        async with semaforo:
            try:
                return await consultar_rama(ip, rama)

            except Exception as error:
                return {
                    "modulo": rama["nombre"],
                    "oid_base": rama["oid"],
                    "exito": False,
                    "datos": [],
                    "error": str(error),
                }

    try:
        respuestas = await asyncio.gather(
            *[
                consultar_limitado(rama)
                for rama in ramas_descubrimiento
            ]
        )

        for resultado in respuestas:
            resultados.append(
                {
                    "modulo": resultado["modulo"],
                    "oid_base": resultado["oid_base"],
                    "exito": resultado["exito"],
                    "cantidad": len(resultado["datos"]),
                    "error": resultado["error"],
                }
            )

            if resultado["exito"]:
                objetos_guardados += guardar_objetos(
                    printer_id,
                    discovery_run_id,
                    resultado["modulo"],
                    resultado["datos"],
                )

            else:
                errores.append(
                    (
                        f'{resultado["modulo"]} '
                        f'{resultado["oid_base"]}: '
                        f'{resultado["error"]}'
                    )
                )

        ramas_exitosas = sum(
            1 for resultado in resultados
            if resultado["exito"]
        )

        if ramas_exitosas == len(ramas_descubrimiento):
            estado = "COMPLETADO"

        elif ramas_exitosas > 0:
            estado = "PARCIAL"

        else:
            estado = "FALLIDO"

        resumen_errores = (
            " | ".join(errores)[:4000]
            if errores
            else None
        )

        finalizar_ejecucion(
            discovery_run_id,
            estado,
            objetos_guardados,
            resumen_errores,
        )

        return {
            "exito": estado != "FALLIDO",
            "printer_id": printer_id,
            "ip": ip,
            "discovery_run_id": discovery_run_id,
            "estado": estado,
            "ramas_consultadas": len(ramas_descubrimiento),
            "ramas_exitosas": ramas_exitosas,
            "objetos_guardados": objetos_guardados,
            "errores": errores,
            "resultados": resultados,
        }

    except Exception as error:
        finalizar_ejecucion(
            discovery_run_id,
            "FALLIDO",
            objetos_guardados,
            str(error)[:4000],
        )

        raise


async def registrar_contadores_produccion(printer_id):
    """Registra una muestra ligera de contadores de fabricante para el histórico diario."""
    impresora = obtener_impresora(printer_id)
    ramas = [
        rama for rama in ramas_para_impresora(impresora)
        if rama["nombre"] in ("RICOH-Production-MIB", "LEXMARK-Production-MIB")
    ]
    if not ramas:
        return {"exito": False, "motivo": "FABRICANTE_SIN_OID_DE_PRODUCCION_VALIDADO"}

    # Evita repetir lecturas SNMP si el dashboard consulta varias veces
    # dentro del mismo minuto. Se conserva una muestra por minuto/equipo.
    minuto_actual = datetime.now(ZONA_HORARIA_PERU).strftime("%Y-%m-%dT%H:%M")
    with get_connection() as connection:
        reciente = connection.execute(
            """
            SELECT 1 FROM printer_metrics_history
            WHERE printer_id = ? AND metric_key LIKE 'produccion_%'
              AND substr(recorded_at, 1, 16) = ?
            LIMIT 1
            """,
            (printer_id, minuto_actual),
        ).fetchone()
    if reciente:
        return {"exito": True, "printer_id": printer_id, "estado": "MUESTRA_RECIENTE_REUTILIZADA"}

    run_id = crear_ejecucion(printer_id)
    semaforo = asyncio.Semaphore(MAX_CONCURRENTES_DESCUBRIMIENTO)

    async def consultar_limitado(rama):
        async with semaforo:
            try:
                return await consultar_rama(impresora["ip"], rama)
            except Exception as error:
                return {"modulo": rama["nombre"], "oid_base": rama["oid"],
                        "exito": False, "datos": [], "error": str(error)}

    try:
        respuestas = await asyncio.gather(*(consultar_limitado(rama) for rama in ramas))
        objetos = 0
        errores = []
        for respuesta in respuestas:
            if respuesta["exito"]:
                objetos += guardar_objetos(
                    printer_id, run_id, respuesta["modulo"], respuesta["datos"]
                )
            else:
                errores.append(f'{respuesta["oid_base"]}: {respuesta["error"]}')

        estado = "COMPLETADO" if not errores else ("PARCIAL" if objetos else "FALLIDO")
        finalizar_ejecucion(run_id, estado, objetos, " | ".join(errores)[:4000] or None)

        if objetos:
            from app.services.discovery_interpreter import interpretar_contadores_produccion
            interpretar_contadores_produccion(run_id)

        return {"exito": objetos > 0, "printer_id": printer_id,
                "discovery_run_id": run_id, "objetos_guardados": objetos,
                "estado": estado, "errores": errores}
    except Exception as error:
        finalizar_ejecucion(run_id, "FALLIDO", 0, str(error)[:4000])
        raise


OID_TABLA_SUMINISTROS = "1.3.6.1.2.1.43.11.1.1"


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


# ============================================================
# DESCUBRIMIENTO DE TODAS LAS IMPRESORAS
# ============================================================

async def descubrir_todas_las_impresoras():
    with get_connection() as connection:
        impresoras = connection.execute(
            """
            SELECT id
            FROM printers
            ORDER BY id
            """
        ).fetchall()

    resultados = []

    for impresora in impresoras:
        try:
            resultado = await descubrir_impresora(
                impresora["id"]
            )

            resultados.append(resultado)

        except Exception as error:
            resultados.append(
                {
                    "exito": False,
                    "printer_id": impresora["id"],
                    "estado": "FALLIDO",
                    "error": str(error),
                }
            )

    return {
        "total_impresoras": len(impresoras),
        "resultados": resultados,
    }
