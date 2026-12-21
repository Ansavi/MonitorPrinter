import json
from datetime import datetime

from app.database import get_connection
from app.services.supplies_service import (
    interpretar_tabla,
    procesar_consumibles,
)


SOURCE = "SNMP_DISCOVERY"

OID_SYS_DESCR = "1.3.6.1.2.1.1.1.0"
OID_SYS_OBJECT_ID = "1.3.6.1.2.1.1.2.0"
OID_SYS_UPTIME = "1.3.6.1.2.1.1.3.0"
OID_SYS_NAME = "1.3.6.1.2.1.1.5.0"

OID_MARKER_TABLE = "1.3.6.1.2.1.43.10.2.1"
OID_SUPPLY_TABLE = "1.3.6.1.2.1.43.11.1.1"
OID_COLORANT_TABLE = "1.3.6.1.2.1.43.12.1.1"
OID_INPUT_TABLE = "1.3.6.1.2.1.43.8.2.1"
OID_OUTPUT_TABLE = "1.3.6.1.2.1.43.9.2.1"
OID_ALERT_TABLE = "1.3.6.1.2.1.43.18.1.1"
OID_IF_TABLE = "1.3.6.1.2.1.2.2.1"


# Printer-MIB: prtMarkerLifeCountUnit
# Se conserva el código SNMP original en los detalles cuando corresponda.
COUNTER_UNITS = {
    1: ("otra", None),
    2: ("desconocida", None),
    3: ("diezmilesimas_de_pulgada", None),
    4: ("micrometros", None),
    5: ("caracteres", None),
    6: ("lineas", None),
    7: ("impresiones", "impresiones"),
    8: ("hojas", "hojas"),
    9: ("filas_de_puntos", None),
    11: ("horas", "horas"),
    12: ("milesimas_de_onza", None),
    13: ("decimas_de_gramo", None),
    14: ("centesimas_de_onza_fluida", None),
    15: ("decimas_de_mililitro", None),
    16: ("pies", "pies"),
    17: ("metros", "metros"),
}


CAPACITY_UNITS = {
    1: "OTRA",
    2: "DESCONOCIDA",
    3: "HOJAS",
    4: "PIES",
    5: "METROS",
    6: "ELEMENTOS",
    7: "PORCENTAJE",
}


# Los estados de las bandejas Printer-MIB son enumeraciones distintas
# de los estados de las interfaces. Se preserva el valor original.
PRINTER_TRAY_STATUS = {
    1: "OTRO",
    2: "DESCONOCIDO",
    3: "DISPONIBLE",
    4: "NO_DISPONIBLE",
}


IF_ADMIN_STATUS = {
    1: "UP",
    2: "DOWN",
    3: "TESTING",
}


IF_OPER_STATUS = {
    1: "UP",
    2: "DOWN",
    3: "TESTING",
    4: "UNKNOWN",
    5: "DORMANT",
    6: "NOT_PRESENT",
    7: "LOWER_LAYER_DOWN",
}


# Printer-MIB: PrtAlertSeverityLevel
ALERT_SEVERITY = {
    1: ("INFORMATIVA", "OTRA"),
    3: ("CRITICA", "CRITICA"),
    4: ("ADVERTENCIA", "CAMBIO_UNARIO"),
    5: ("ADVERTENCIA", "CAMBIO_BINARIO"),
}


# Printer-MIB: PrtAlertTrainingLevel
ALERT_TRAINING = {
    1: "OTRO",
    2: "DESCONOCIDO",
    3: "SIN_ENTRENAMIENTO",
    4: "ENTRENADO",
    5: "SERVICIO_TECNICO",
    6: "GESTION",
    7: "SIN_INTERVENCION",
}


# Printer-MIB: PrtMarkerColorantRole
COLORANT_ROLES = {
    1: "OTRO",
    2: "DESCONOCIDO",
    3: "PROCESO",
    4: "ESPECIAL",
}


def ahora():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def numero(valor):
    try:
        return float(str(valor).strip())
    except (TypeError, ValueError):
        return None


def entero(valor):
    resultado = numero(valor)

    if resultado is None or not resultado.is_integer():
        return None

    return int(resultado)


def texto_valido(valor):
    return valor is not None and bool(str(valor).strip())


def separar_oid(oid):
    partes = str(oid).strip(".").split(".")

    try:
        return [int(x) for x in partes]
    except ValueError:
        return []


def pertenece_a(oid, base):
    return str(oid).startswith(base + ".")


def indice_columna(oid, base):
    partes_oid = separar_oid(oid)
    partes_base = separar_oid(base)

    if len(partes_oid) <= len(partes_base):
        return None

    if partes_oid[:len(partes_base)] != partes_base:
        return None

    return partes_oid[len(partes_base)], tuple(
        partes_oid[len(partes_base) + 1:]
    )


def traducir_estado_interfaz(valor, tabla_estados):
    codigo = entero(valor)

    if codigo is None:
        return "NO_VERIFICADO"

    return tabla_estados.get(codigo, "DESCONOCIDO")


def guardar_capacidad(
    connection,
    printer_id,
    key,
    nombre,
    estado,
    evidencia,
    oid=None,
    detalles=None,
):
    fecha = ahora()

    connection.execute(
        """
        INSERT INTO printer_capabilities (
            printer_id, capability_key, display_name,
            support_status, evidence_type, source,
            source_oid, details_json, last_seen, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(printer_id, capability_key, source)
        DO UPDATE SET
            display_name = excluded.display_name,
            support_status = excluded.support_status,
            evidence_type = excluded.evidence_type,
            source_oid = excluded.source_oid,
            details_json = excluded.details_json,
            last_seen = excluded.last_seen,
            updated_at = excluded.updated_at
        """,
        (
            printer_id,
            key,
            nombre,
            estado,
            evidencia,
            SOURCE,
            oid,
            json.dumps(detalles or {}, ensure_ascii=False),
            fecha,
            fecha,
        ),
    )


def guardar_metric(
    connection,
    printer_id,
    key,
    nombre,
    categoria,
    valor,
    unidad,
    oid,
    calidad="OBSERVADO",
    observed_at=None,
):
    if valor is None:
        return

    fecha = observed_at or ahora()
    valor_numerico = numero(valor)

    # Un contador acumulado no vuelve a 0: esa lectura es invalida.
    from app.services.plausibilidad import lectura_cero_invalida
    if lectura_cero_invalida(connection, printer_id, key, valor_numerico, oid):
        return

    # La tabla actual identifica una métrica por printer_id + metric_key + source.
    # Para producción, conservar una fila actual independiente por OID evita que
    # dos contadores semánticamente relacionados se sobrescriban entre sí.
    # El historial mantiene la clave semántica original y diferencia por source_oid.
    metric_key_actual = (
        f"{key}__{str(oid).strip().strip('.').replace('.', '_')}"
        if categoria == "produccion" and oid
        else key
    )

    valor_texto = (
        None if valor_numerico is not None else str(valor)
    )

    connection.execute(
        """
        INSERT INTO printer_metrics (
            printer_id, metric_key, display_name, category,
            value_numeric, value_text, unit, source,
            source_oid, quality, observed_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(printer_id, metric_key, source)
        DO UPDATE SET
            display_name = excluded.display_name,
            category = excluded.category,
            value_numeric = excluded.value_numeric,
            value_text = excluded.value_text,
            unit = excluded.unit,
            source_oid = excluded.source_oid,
            quality = excluded.quality,
            observed_at = excluded.observed_at
        """,
        (
            printer_id,
            metric_key_actual,
            nombre,
            categoria,
            valor_numerico,
            valor_texto,
            unidad,
            SOURCE,
            oid,
            calidad,
            fecha,
        ),
    )

    actualizado = connection.execute(
        """
        UPDATE printer_metrics_history
        SET
            display_name = ?,
            category = ?,
            value_numeric = ?,
            value_text = ?,
            unit = ?,
            quality = ?
        WHERE printer_id = ?
          AND metric_key = ?
          AND source = ?
          AND source_oid = ?
          AND recorded_at = ?
        """,
        (
            nombre,
            categoria,
            valor_numerico,
            valor_texto,
            unidad,
            calidad,
            printer_id,
            key,
            SOURCE,
            oid,
            fecha,
        ),
    )

    if actualizado.rowcount == 0:
        connection.execute(
            """
            INSERT INTO printer_metrics_history (
                printer_id, metric_key, display_name, category,
                value_numeric, value_text, unit, source,
                source_oid, quality, recorded_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                printer_id,
                key,
                nombre,
                categoria,
                valor_numerico,
                valor_texto,
                unidad,
                SOURCE,
                oid,
                calidad,
                fecha,
            ),
        )


def guardar_hardware(
    connection,
    printer_id,
    key,
    tipo,
    nombre,
    estado,
    oid,
    detalles=None,
):
    connection.execute(
        """
        INSERT INTO printer_hardware (
            printer_id, component_key, component_type,
            name, status, source, source_oid,
            details_json, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(printer_id, component_key, source)
        DO UPDATE SET
            component_type = excluded.component_type,
            name = excluded.name,
            status = excluded.status,
            source_oid = excluded.source_oid,
            details_json = excluded.details_json,
            updated_at = excluded.updated_at
        """,
        (
            printer_id,
            key,
            tipo,
            nombre,
            estado,
            SOURCE,
            oid,
            json.dumps(detalles or {}, ensure_ascii=False),
            ahora(),
        ),
    )


def interpretar_sistema(connection, printer_id, objetos, fecha):
    por_oid = {o["oid"]: o for o in objetos}

    campos = [
        (
            OID_SYS_DESCR,
            "system_description",
            "Descripción del sistema",
            "identificacion",
            "texto",
        ),
        (
            OID_SYS_OBJECT_ID,
            "system_object_id",
            "Identificador del fabricante",
            "identificacion",
            "oid",
        ),
        (
            OID_SYS_NAME,
            "system_name",
            "Nombre del sistema",
            "identificacion",
            "texto",
        ),
    ]

    for oid, key, nombre, categoria, unidad in campos:
        objeto = por_oid.get(oid)

        if objeto and texto_valido(objeto["value_text"]):
            guardar_metric(
                connection,
                printer_id,
                key,
                nombre,
                categoria,
                objeto["value_text"],
                unidad,
                oid,
                observed_at=fecha,
            )

    objeto = por_oid.get(OID_SYS_UPTIME)

    if objeto:
        ticks = numero(objeto["value_text"])

        if ticks is not None:
            guardar_metric(
                connection,
                printer_id,
                "system_uptime_ticks",
                "Tiempo activo del sistema",
                "sistema",
                ticks,
                "centésimas_de_segundo",
                OID_SYS_UPTIME,
                observed_at=fecha,
            )


# Contadores de producción Ricoh verificados por OID. Los contadores
# especiales B/N se conservan como lecturas independientes, pero comparten
# la misma métrica semántica para que el resumen diario sume ambos deltas.
PRODUCTION_COUNTERS_BY_OID = {
    "1.3.6.1.4.1.367.3.2.1.2.19.5.1.9.3": (
        "produccion_copias_bn", "Copias B/N"
    ),
    "1.3.6.1.4.1.367.3.2.1.2.19.5.1.9.4": (
        "produccion_copias_bn", "Copias B/N (especial)"
    ),
    "1.3.6.1.4.1.367.3.2.1.2.19.5.1.9.5": (
        "produccion_copias_color", "Copias color"
    ),
    "1.3.6.1.4.1.367.3.2.1.2.19.5.1.9.9": (
        "produccion_impresiones_bn", "Impresiones B/N"
    ),
    "1.3.6.1.4.1.367.3.2.1.2.19.5.1.9.10": (
        "produccion_impresiones_bn", "Impresiones B/N (especial)"
    ),
    "1.3.6.1.4.1.367.3.2.1.2.19.5.1.9.11": (
        "produccion_impresiones_color", "Impresiones color"
    ),
}


def interpretar_contadores_produccion(discovery_run_id):
    """Interpreta únicamente OID de producción con semántica validada."""
    with get_connection() as connection:
        ejecucion = connection.execute(
            """
            SELECT id, printer_id, status, completed_at
            FROM printer_discovery_runs
            WHERE id = ?
            """,
            (discovery_run_id,),
        ).fetchone()

        if not ejecucion:
            raise ValueError(
                f"No existe la ejecución {discovery_run_id}."
            )

        if ejecucion["status"] not in ("COMPLETADO", "PARCIAL"):
            raise ValueError(
                "La ejecución no es válida para interpretar producción: "
                + str(ejecucion["status"])
            )

        objetos = connection.execute(
            """
            SELECT oid, value_text, observed_at
            FROM printer_discovery_objects
            WHERE discovery_run_id = ?
            """,
            (discovery_run_id,),
        ).fetchall()

        fecha = ejecucion["completed_at"] or ahora()
        printer_id = ejecucion["printer_id"]
        interpretados = 0
        ignorados = 0

        for objeto in objetos:
            oid = str(objeto["oid"] or "").strip().strip(".")
            definicion = PRODUCTION_COUNTERS_BY_OID.get(oid)
            if definicion is None:
                ignorados += 1
                continue

            metric_key, display_name = definicion
            valor = numero(objeto["value_text"])
            if valor is None or valor < 0:
                ignorados += 1
                continue

            guardar_metric(
                connection,
                printer_id,
                metric_key,
                display_name,
                "produccion",
                valor,
                "hojas",
                oid,
                calidad="OBSERVADO",
                observed_at=objeto["observed_at"] or fecha,
            )
            interpretados += 1

        connection.commit()

        return {
            "exito": interpretados > 0,
            "printer_id": printer_id,
            "discovery_run_id": discovery_run_id,
            "contadores_interpretados": interpretados,
            "objetos_ignorados": ignorados,
        }


def interpretar_contadores(connection, printer_id, objetos, fecha):
    tabla = {}

    for objeto in objetos:
        dato = indice_columna(objeto["oid"], OID_MARKER_TABLE)

        if dato is None:
            continue

        columna, indice = dato
        tabla.setdefault(indice, {})[columna] = objeto

    for indice, columnas in tabla.items():
        unidad_obj = columnas.get(3)
        contador_obj = columnas.get(4)

        if not contador_obj:
            continue

        contador = numero(contador_obj["value_text"])

        if contador is None:
            continue

        codigo_unidad = (
            entero(unidad_obj["value_text"])
            if unidad_obj else None
        )

        nombre_unidad, unidad_normalizada = COUNTER_UNITS.get(
            codigo_unidad,
            ("no_identificada", None),
        )

        unidad = unidad_normalizada or nombre_unidad

        guardar_metric(
            connection,
            printer_id,
            "marker_life_count_" + "_".join(map(str, indice)),
            "Contador acumulado del marcador",
            "impresion",
            contador,
            unidad,
            contador_obj["oid"],
            calidad=(
                "OBSERVADO"
                if unidad_normalizada
                else "UNIDAD_NO_NORMALIZADA"
            ),
            observed_at=fecha,
        )

        guardar_capacidad(
            connection,
            printer_id,
            "impresion",
            "Impresión",
            "DETECTADO",
            "OID_PRINTER_MIB",
            contador_obj["oid"],
            {
                "indice_marcador": indice,
                "unidad_codigo": codigo_unidad,
                "unidad": unidad,
            },
        )


def interpretar_interfaces(connection, printer_id, objetos, fecha):
    tabla = {}

    for objeto in objetos:
        dato = indice_columna(objeto["oid"], OID_IF_TABLE)

        if dato is None:
            continue

        columna, indice = dato

        if not indice:
            continue

        tabla.setdefault(indice[0], {})[columna] = objeto

    for indice, columnas in tabla.items():
        descripcion = columnas.get(2)
        velocidad = columnas.get(5)
        estado_admin = columnas.get(7)
        estado_oper = columnas.get(8)

        nombre = (
            descripcion["value_text"]
            if descripcion and texto_valido(descripcion["value_text"])
            else f"Interfaz {indice}"
        )

        estado_legible = traducir_estado_interfaz(
            estado_oper["value_text"] if estado_oper else None,
            IF_OPER_STATUS,
        )

        detalles = {
            str(col): obj["value_text"]
            for col, obj in columnas.items()
        }

        detalles["admin_status_label"] = traducir_estado_interfaz(
            estado_admin["value_text"] if estado_admin else None,
            IF_ADMIN_STATUS,
        )

        detalles["oper_status_label"] = estado_legible

        guardar_hardware(
            connection,
            printer_id,
            f"interface_{indice}",
            "interfaz_red",
            nombre,
            estado_legible,
            descripcion["oid"] if descripcion else None,
            detalles,
        )

        if velocidad:
            valor = numero(velocidad["value_text"])

            if valor is not None:
                guardar_metric(
                    connection,
                    printer_id,
                    f"interface_{indice}_speed",
                    f"Velocidad de {nombre}",
                    "red",
                    valor,
                    "bits_por_segundo",
                    velocidad["oid"],
                    observed_at=fecha,
                )

        for columna, sufijo, etiqueta, unidad in (
            (10, "in_octets", "Bytes recibidos", "bytes"),
            (16, "out_octets", "Bytes enviados", "bytes"),
            (14, "in_errors", "Errores recibidos", "errores"),
            (20, "out_errors", "Errores enviados", "errores"),
        ):
            objeto = columnas.get(columna)

            if objeto:
                guardar_metric(
                    connection,
                    printer_id,
                    f"interface_{indice}_{sufijo}",
                    f"{etiqueta} - {nombre}",
                    "red",
                    objeto["value_text"],
                    unidad,
                    objeto["oid"],
                    observed_at=fecha,
                )


def obtener_valor(columnas, numero_columna):
    objeto = columnas.get(numero_columna)

    if not objeto:
        return None

    return objeto["value_text"]


def obtener_texto(columnas, numero_columna):
    valor = obtener_valor(columnas, numero_columna)

    if texto_valido(valor):
        return str(valor).strip()

    return None


def obtener_cantidad_no_negativa(columnas, numero_columna):
    valor = obtener_valor(columnas, numero_columna)
    cantidad = numero(valor)

    if cantidad is None or cantidad < 0:
        return None

    return cantidad


def traducir_estado_bandeja(valor):
    codigo = entero(valor)

    if codigo is None:
        return "NO_VERIFICADO"

    return PRINTER_TRAY_STATUS.get(codigo, "NO_VERIFICADO")


def traducir_unidad_capacidad(valor):
    codigo = entero(valor)

    if codigo is None:
        return None

    return CAPACITY_UNITS.get(codigo)


def agrupar_tabla(objetos, prefijo):
    tabla = {}

    for objeto in objetos:
        dato = indice_columna(objeto["oid"], prefijo)

        if dato is None:
            continue

        columna, indice = dato

        if not indice:
            continue

        tabla.setdefault(indice, {})[columna] = objeto

    return tabla


def interpretar_bandejas_entrada(
    connection,
    printer_id,
    objetos,
):
    tabla = agrupar_tabla(objetos, OID_INPUT_TABLE)
    interpretadas = 0

    for indice, columnas in tabla.items():
        nombre_reportado = obtener_texto(columnas, 15)

        if (
            nombre_reportado
            and not nombre_reportado.strip().upper().startswith("DID:")
        ):
            nombre = nombre_reportado
        else:
            nombre = f"Bandeja de entrada {indice[-1]}"

        estado = traducir_estado_bandeja(
            obtener_valor(columnas, 11)
        )

        unidad_codigo = entero(obtener_valor(columnas, 8))
        unidad = traducir_unidad_capacidad(
            obtener_valor(columnas, 8)
        )

        maximo = obtener_cantidad_no_negativa(columnas, 9)
        nivel = obtener_cantidad_no_negativa(columnas, 10)

        dimensiones = {
            "unidad_codigo": entero(obtener_valor(columnas, 3)),
            "feed_direction_declared": obtener_valor(columnas, 4),
            "feed_direction_chosen": obtener_valor(columnas, 5),
            "cross_feed_direction_declared": obtener_valor(columnas, 6),
            "cross_feed_direction_chosen": obtener_valor(columnas, 7),
        }

        detalles = {
            "indice_snmp": list(indice),
            "tipo_codigo": entero(obtener_valor(columnas, 2)),
            "estado_codigo_original": obtener_valor(columnas, 11),
            "estado_normalizado": estado,
            "nombre": nombre,
            "nombre_reportado": nombre_reportado,
            "nombre_medio": obtener_texto(columnas, 12),
            "peso_medio_codigo": obtener_valor(columnas, 13),
            "tipo_medio_codigo": obtener_valor(columnas, 14),
            "fabricante": obtener_texto(columnas, 16),
            "modelo": obtener_texto(columnas, 17),
            "version": obtener_texto(columnas, 18),
            "numero_serie": obtener_texto(columnas, 19),
            "unidad_capacidad_codigo": unidad_codigo,
            "unidad_capacidad": unidad,
            "capacidad_maxima": maximo,
            "nivel_actual": nivel,
            "dimensiones": dimensiones,
            "columnas_originales": {
                str(col): obj["value_text"]
                for col, obj in columnas.items()
            },
        }

        objeto_nombre = columnas.get(15)
        objeto_estado = columnas.get(11)

        guardar_hardware(
            connection,
            printer_id,
            "input_tray_" + "_".join(map(str, indice)),
            "bandeja_entrada",
            nombre,
            estado,
            (
                objeto_nombre["oid"]
                if objeto_nombre
                else objeto_estado["oid"] if objeto_estado
                else next(iter(columnas.values()))["oid"]
            ),
            detalles,
        )

        interpretadas += 1

    return interpretadas


def interpretar_bandejas_salida(
    connection,
    printer_id,
    objetos,
):
    tabla = agrupar_tabla(objetos, OID_OUTPUT_TABLE)
    interpretadas = 0

    for indice, columnas in tabla.items():
        nombre = (
            obtener_texto(columnas, 7)
            or obtener_texto(columnas, 8)
            or f"Bandeja de salida {indice[-1]}"
        )

        estado = traducir_estado_bandeja(
            obtener_valor(columnas, 6)
        )

        unidad_codigo = entero(obtener_valor(columnas, 3))
        unidad = traducir_unidad_capacidad(
            obtener_valor(columnas, 3)
        )

        maximo = obtener_cantidad_no_negativa(columnas, 4)
        restante = obtener_cantidad_no_negativa(columnas, 5)

        dimensiones = {
            "unidad_codigo": entero(obtener_valor(columnas, 14)),
            "feed_direction_declared": obtener_valor(columnas, 15),
            "feed_direction_chosen": obtener_valor(columnas, 16),
            "cross_feed_direction_declared": obtener_valor(columnas, 17),
            "cross_feed_direction_chosen": obtener_valor(columnas, 18),
        }

        detalles = {
            "indice_snmp": list(indice),
            "tipo_codigo": entero(obtener_valor(columnas, 2)),
            "estado_codigo_original": obtener_valor(columnas, 6),
            "estado_normalizado": estado,
            "nombre": nombre,
            "descripcion": obtener_texto(columnas, 8),
            "fabricante": None,
            "fabricante_valor_original": obtener_texto(columnas, 9),
            "modelo": obtener_texto(columnas, 10),
            "version": obtener_texto(columnas, 11),
            "numero_serie": None,
            "numero_serie_valor_original": obtener_texto(columnas, 12),
            "unidad_capacidad_codigo": unidad_codigo,
            "unidad_capacidad": unidad,
            "capacidad_maxima": maximo,
            "capacidad_restante": restante,
            "dimensiones": dimensiones,
            "orden_apilado_codigo": obtener_valor(columnas, 19),
            "bursting_codigo": obtener_valor(columnas, 20),
            "decollating_codigo": obtener_valor(columnas, 21),
            "orientacion_entrega_codigo": obtener_valor(columnas, 22),
            "offset_stacking_codigo": obtener_valor(columnas, 23),
            "universal_size_codigo": obtener_valor(columnas, 24),
            "columnas_originales": {
                str(col): obj["value_text"]
                for col, obj in columnas.items()
            },
        }

        objeto_nombre = columnas.get(7)
        objeto_estado = columnas.get(6)

        guardar_hardware(
            connection,
            printer_id,
            "output_tray_" + "_".join(map(str, indice)),
            "bandeja_salida",
            nombre,
            estado,
            (
                objeto_nombre["oid"]
                if objeto_nombre
                else objeto_estado["oid"] if objeto_estado
                else next(iter(columnas.values()))["oid"]
            ),
            detalles,
        )

        interpretadas += 1

    return interpretadas


def interpretar_bandejas(connection, printer_id, objetos):
    entradas = interpretar_bandejas_entrada(
        connection,
        printer_id,
        objetos,
    )

    salidas = interpretar_bandejas_salida(
        connection,
        printer_id,
        objetos,
    )

    return {
        "entradas": entradas,
        "salidas": salidas,
    }


def _debe_guardar_historial_suministro(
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


def interpretar_consumibles(
    connection,
    printer_id,
    objetos,
    fecha,
):
    datos = [
        {
            "oid": objeto["oid"],
            "valor": objeto["value_text"],
        }
        for objeto in objetos
        if pertenece_a(objeto["oid"], OID_SUPPLY_TABLE)
    ]

    if not datos:
        return {
            "detectados": 0,
            "incompletos": 0,
        }

    tabla = interpretar_tabla(datos)
    consumibles, incompletos = procesar_consumibles(tabla)

    guardados = 0

    for consumible in consumibles:
        indice_dispositivo = entero(
            consumible.get("indice_dispositivo")
        )
        indice_suministro = entero(
            consumible.get("indice")
        )

        if indice_dispositivo is None or indice_suministro is None:
            continue

        nombre = consumible.get("nombre")
        clase = entero(consumible.get("clase"))

        tipo = entero(
            consumible.get("tipo_snmp")
        )

        if tipo is None:
            tipo = entero(consumible.get("tipo_code"))

        unidad = entero(consumible.get("unidad_snmp"))
        capacidad = numero(consumible.get("capacidad_maxima"))
        nivel = numero(consumible.get("nivel"))
        porcentaje = numero(consumible.get("porcentaje"))

        oid_nivel = (
            f"{OID_SUPPLY_TABLE}.9."
            f"{indice_dispositivo}.{indice_suministro}"
        )

        connection.execute(
            """
            INSERT INTO printer_supplies (
                printer_id, device_index, supply_index,
                name, class_code, type_code, unit_code,
                level, max_capacity, percentage,
                source, source_oid, observed_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(printer_id, device_index, supply_index)
            DO UPDATE SET
                name = excluded.name,
                class_code = excluded.class_code,
                type_code = excluded.type_code,
                unit_code = excluded.unit_code,
                level = excluded.level,
                max_capacity = excluded.max_capacity,
                percentage = excluded.percentage,
                source = excluded.source,
                source_oid = excluded.source_oid,
                observed_at = excluded.observed_at
            """,
            (
                printer_id,
                indice_dispositivo,
                indice_suministro,
                nombre,
                clase,
                tipo,
                unidad,
                nivel,
                capacidad,
                porcentaje,
                SOURCE,
                oid_nivel,
                fecha,
            ),
        )

        existe_historial = not _debe_guardar_historial_suministro(
            connection,
            printer_id,
            indice_dispositivo,
            indice_suministro,
            nivel,
            porcentaje,
            fecha,
        )

        if not existe_historial:
            connection.execute(
                """
                INSERT INTO printer_supplies_history (
                    printer_id, device_index, supply_index,
                    name, class_code, type_code, unit_code,
                    level, max_capacity, percentage,
                    source, source_oid, recorded_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    printer_id,
                    indice_dispositivo,
                    indice_suministro,
                    nombre,
                    clase,
                    tipo,
                    unidad,
                    nivel,
                    capacidad,
                    porcentaje,
                    SOURCE,
                    oid_nivel,
                    fecha,
                ),
            )

        guardados += 1

    guardar_capacidad(
        connection,
        printer_id,
        "tabla_consumibles",
        "Tabla de consumibles",
        "DETECTADO",
        "OID_PRINTER_MIB",
        OID_SUPPLY_TABLE,
        {
            "objetos_observados": len(datos),
            "consumibles_interpretados": guardados,
            "lecturas_incompletas": incompletos,
            "interpretacion_detallada": True,
        },
    )

    return {
        "detectados": guardados,
        "incompletos": incompletos,
    }


def interpretar_suministros_directo(printer_id, objetos):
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


def interpretar_colorantes(connection, printer_id, objetos):
    tabla = agrupar_tabla(objetos, OID_COLORANT_TABLE)
    colorantes = []

    # Printer-MIB prtMarkerColorantTable:
    # 2 = markerIndex, 3 = role, 4 = value, 5 = tonality.
    # No existen columnas estándar 6 y 7 en esta tabla.
    for indice, columnas in tabla.items():
        rol_codigo = entero(obtener_valor(columnas, 3))
        rol = COLORANT_ROLES.get(rol_codigo, "NO_IDENTIFICADO")

        valor = obtener_texto(columnas, 4)
        tonalidad_codigo = entero(obtener_valor(columnas, 5))

        marcador = entero(obtener_valor(columnas, 2))

        # El texto de prtMarkerColorantValue suele identificar el color
        # (por ejemplo, cyan, magenta, yellow, black o un color especial).
        nombre = valor or (
            rol if rol != "NO_IDENTIFICADO"
            else f"Colorante {'_'.join(map(str, indice))}"
        )

        detalles = {
            "indice_snmp": list(indice),
            "indice_marcador": marcador,
            "rol_codigo": rol_codigo,
            "rol": rol,
            "valor_colorante": valor,
            "tonalidad_codigo": tonalidad_codigo,
            "nombre": nombre,
            "columnas_originales": {
                str(col): obj["value_text"]
                for col, obj in columnas.items()
            },
        }

        objeto_referencia = (
            columnas.get(4)
            or columnas.get(3)
            or next(iter(columnas.values()))
        )

        clave = "colorante_" + "_".join(map(str, indice))

        guardar_capacidad(
            connection,
            printer_id,
            clave,
            nombre,
            "DETECTADO",
            "OID_PRINTER_MIB",
            objeto_referencia["oid"],
            detalles,
        )

        colorantes.append(detalles)

    if colorantes:
        guardar_capacidad(
            connection,
            printer_id,
            "tabla_colorantes",
            "Tabla de colorantes",
            "DETECTADO",
            "OID_PRINTER_MIB",
            OID_COLORANT_TABLE,
            {
                "cantidad": len(colorantes),
                "colorantes": colorantes,
                "interpretacion_detallada": True,
            },
        )

    return len(colorantes)


def interpretar_alertas(
    connection,
    printer_id,
    objetos,
    fecha,
    reconciliar=False,
):
    tabla = agrupar_tabla(objetos, OID_ALERT_TABLE)

    alertas_vistas = set()
    interpretadas = 0

    for indice, columnas in tabla.items():
        if not indice:
            continue

        severidad_codigo = entero(obtener_valor(columnas, 2))
        entrenamiento_codigo = entero(obtener_valor(columnas, 3))

        severidad, severidad_detalle = ALERT_SEVERITY.get(
            severidad_codigo,
            ("INFORMATIVA", "NO_IDENTIFICADA"),
        )

        entrenamiento = ALERT_TRAINING.get(
            entrenamiento_codigo,
            "NO_IDENTIFICADO",
        )

        grupo = obtener_valor(columnas, 4)
        grupo_indice = obtener_valor(columnas, 5)
        ubicacion = obtener_texto(columnas, 6)
        codigo = obtener_valor(columnas, 7)
        descripcion = obtener_texto(columnas, 8)

        if not descripcion:
            descripcion = (
                f"Alerta Printer-MIB código {codigo}"
                if codigo is not None
                else "Alerta Printer-MIB sin descripción"
            )

        alert_key = "printer_mib_alert_" + "_".join(
            map(str, indice)
        )

        alertas_vistas.add(alert_key)

        detalles = {
            "indice_snmp": list(indice),
            "severidad_codigo": severidad_codigo,
            "severidad": severidad,
            "severidad_detalle": severidad_detalle,
            "nivel_entrenamiento_codigo": entrenamiento_codigo,
            "nivel_entrenamiento": entrenamiento,
            "grupo_codigo": grupo,
            "grupo_indice": grupo_indice,
            "ubicacion": ubicacion,
            "codigo": codigo,
            "descripcion": descripcion,
            "columnas_originales": {
                str(col): obj["value_text"]
                for col, obj in columnas.items()
            },
        }

        existente = connection.execute(
            """
            SELECT id, first_seen
            FROM printer_alerts
            WHERE printer_id = ?
              AND alert_key = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (printer_id, alert_key),
        ).fetchone()

        if existente:
            connection.execute(
                """
                UPDATE printer_alerts
                SET severity = ?,
                    status = 'ACTIVA',
                    message = ?,
                    source = ?,
                    details_json = ?,
                    last_seen = ?,
                    resolved_at = NULL
                WHERE id = ?
                """,
                (
                    severidad,
                    descripcion,
                    SOURCE,
                    json.dumps(detalles, ensure_ascii=False),
                    fecha,
                    existente["id"],
                ),
            )
        else:
            connection.execute(
                """
                INSERT INTO printer_alerts (
                    printer_id,
                    alert_key,
                    severity,
                    status,
                    message,
                    source,
                    details_json,
                    first_seen,
                    last_seen,
                    resolved_at
                )
                VALUES (?, ?, ?, 'ACTIVA', ?, ?, ?, ?, ?, NULL)
                """,
                (
                    printer_id,
                    alert_key,
                    severidad,
                    descripcion,
                    SOURCE,
                    json.dumps(detalles, ensure_ascii=False),
                    fecha,
                    fecha,
                ),
            )

        interpretadas += 1

    # Solo se resuelven alertas anteriores cuando la ejecución terminó
    # correctamente y se obtuvo información de la tabla de alertas.
    # Una ejecución parcial o una tabla vacía nunca resuelve alertas.
    if reconciliar and alertas_vistas:
        activas = connection.execute(
            """
            SELECT id, alert_key
            FROM printer_alerts
            WHERE printer_id = ?
              AND source = ?
              AND status = 'ACTIVA'
            """,
            (printer_id, SOURCE),
        ).fetchall()

        for alerta in activas:
            if alerta["alert_key"] not in alertas_vistas:
                connection.execute(
                    """
                    UPDATE printer_alerts
                    SET status = 'RESUELTA',
                        resolved_at = ?,
                        last_seen = ?
                    WHERE id = ?
                    """,
                    (
                        fecha,
                        fecha,
                        alerta["id"],
                    ),
                )

    return {
        "interpretadas": interpretadas,
        "activas_observadas": len(alertas_vistas),
    }


def interpretar_tablas_detectadas(
    connection,
    printer_id,
    objetos,
):
    prefijos = [
        (
            OID_INPUT_TABLE,
            "bandejas_entrada",
            "Bandejas de entrada",
            True,
        ),
        (
            OID_OUTPUT_TABLE,
            "bandejas_salida",
            "Bandejas de salida",
            True,
        ),
        (
            OID_COLORANT_TABLE,
            "tabla_colorantes",
            "Tabla de colorantes",
            True,
        ),
        (
            OID_ALERT_TABLE,
            "tabla_alertas",
            "Tabla de alertas",
            True,
        ),
    ]

    oids = [o["oid"] for o in objetos]

    for prefijo, key, nombre, detallada in prefijos:
        encontrados = [
            oid for oid in oids
            if pertenece_a(oid, prefijo)
        ]

        if encontrados:
            guardar_capacidad(
                connection,
                printer_id,
                key,
                nombre,
                "DETECTADO",
                "OID_PRINTER_MIB",
                prefijo,
                {
                    "objetos_observados": len(encontrados),
                    "interpretacion_detallada": detallada,
                },
            )


def interpretar_ejecucion(discovery_run_id):
    with get_connection() as connection:
        ejecucion = connection.execute(
            """
            SELECT id, printer_id, status, completed_at
            FROM printer_discovery_runs
            WHERE id = ?
            """,
            (discovery_run_id,),
        ).fetchone()

        if not ejecucion:
            raise ValueError(
                f"No existe la ejecución {discovery_run_id}."
            )

        if ejecucion["status"] not in ("COMPLETADO", "PARCIAL"):
            raise ValueError(
                "La ejecución no es válida para interpretación: "
                + str(ejecucion["status"])
            )

        objetos = connection.execute(
            """
            SELECT oid, value_text, mib_module, observed_at
            FROM printer_discovery_objects
            WHERE discovery_run_id = ?
            ORDER BY oid
            """,
            (discovery_run_id,),
        ).fetchall()

        objetos = [dict(o) for o in objetos]

        if not objetos:
            raise ValueError(
                "La ejecución no contiene objetos SNMP."
            )

        fecha = ejecucion["completed_at"] or ahora()
        printer_id = ejecucion["printer_id"]

        interpretar_sistema(
            connection, printer_id, objetos, fecha
        )

        interpretar_contadores(
            connection, printer_id, objetos, fecha
        )

        interpretar_interfaces(
            connection, printer_id, objetos, fecha
        )

        consumibles = interpretar_consumibles(
            connection, printer_id, objetos, fecha
        )

        colorantes = interpretar_colorantes(
            connection, printer_id, objetos
        )

        alertas = interpretar_alertas(
            connection,
            printer_id,
            objetos,
            fecha,
            reconciliar=(ejecucion["status"] == "COMPLETADO"),
        )

        interpretar_tablas_detectadas(
            connection, printer_id, objetos
        )

        bandejas = interpretar_bandejas(
            connection, printer_id, objetos
        )

        connection.commit()

        resumen = {
            "exito": True,
            "printer_id": printer_id,
            "discovery_run_id": discovery_run_id,
            "objetos_analizados": len(objetos),
            "consumibles_interpretados": consumibles["detectados"],
            "consumibles_incompletos": consumibles["incompletos"],
            "colorantes_interpretados": colorantes,
            "alertas_interpretadas": alertas["interpretadas"],
            "alertas_activas_observadas": alertas["activas_observadas"],
            "bandejas_entrada": bandejas["entradas"],
            "bandejas_salida": bandejas["salidas"],
            "capacidades": connection.execute(
                """
                SELECT COUNT(*) FROM printer_capabilities
                WHERE printer_id = ? AND source = ?
                """,
                (printer_id, SOURCE),
            ).fetchone()[0],
            "metricas": connection.execute(
                """
                SELECT COUNT(*) FROM printer_metrics
                WHERE printer_id = ? AND source = ?
                """,
                (printer_id, SOURCE),
            ).fetchone()[0],
            "hardware": connection.execute(
                """
                SELECT COUNT(*) FROM printer_hardware
                WHERE printer_id = ? AND source = ?
                """,
                (printer_id, SOURCE),
            ).fetchone()[0],
        }

        return resumen
