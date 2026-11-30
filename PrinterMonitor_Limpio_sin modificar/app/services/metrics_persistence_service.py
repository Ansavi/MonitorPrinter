"""
Persistencia del desglose de producción de impresoras.

Este módulo guarda contadores SNMP ya identificados y normalizados.
No consulta SNMP ni intenta deducir si un contador es copia o impresión:
esa clasificación debe venir del intérprete SNMP con evidencia (OID).

Esquema compatible con:
- printer_metrics
- printer_metrics_history

Uso esperado:
    guardar_desglose_produccion(
        connection,
        printer_id,
        {
            "produccion_impresiones_bn": {
                "valor": 12345,
                "oid": "1.3.6.1....",
                "unidad": "hojas",
            },
            "produccion_copias_bn": 678,
            "produccion_impresiones_color": None,
            "produccion_copias_color": None,
        },
        fecha="2026-11-26 14:00:00",
    )

Los valores son contadores acumulados, no producción diaria.
La producción diaria se calcula comparando lecturas históricas.
"""

from datetime import datetime
from typing import Any, Mapping, Optional


METRICAS_PRODUCCION = {
    "produccion_impresiones_bn": {
        "display_name": "Contador acumulado de impresiones en blanco y negro",
        "category": "produccion_impresiones_bn",
    },
    "produccion_copias_bn": {
        "display_name": "Contador acumulado de copias en blanco y negro",
        "category": "produccion_copias_bn",
    },
    "produccion_impresiones_color": {
        "display_name": "Contador acumulado de impresiones a color",
        "category": "produccion_impresiones_color",
    },
    "produccion_copias_color": {
        "display_name": "Contador acumulado de copias a color",
        "category": "produccion_copias_color",
    },
}


def _normalizar_observacion(dato: Any):
    """Acepta un número o un dict con valor, oid, unidad y calidad."""
    if dato is None:
        return None

    if isinstance(dato, Mapping):
        valor = dato.get("valor", dato.get("value"))
        oid = dato.get("oid") or dato.get("source_oid")
        unidad = dato.get("unidad") or dato.get("unit") or "hojas"
        calidad = dato.get("calidad") or dato.get("quality") or "OBSERVADO"
    else:
        valor = dato
        oid = None
        unidad = "hojas"
        calidad = "OBSERVADO"

    if isinstance(valor, bool):
        return None

    try:
        numero = float(valor)
    except (TypeError, ValueError):
        return None

    if numero < 0:
        return None

    if numero.is_integer():
        numero = int(numero)

    return {
        "valor": numero,
        "oid": str(oid) if oid else None,
        "unidad": str(unidad),
        "calidad": str(calidad),
    }


def guardar_desglose_produccion(
    connection,
    printer_id: int,
    contadores: Mapping[str, Any],
    fecha: Optional[str] = None,
    source: str = "SNMP",
) -> int:
    """
    Guarda las métricas de producción disponibles en la BD existente.

    Args:
        connection: conexión SQLite abierta; la transacción la controla
                    el llamador.
        printer_id: ID existente en la tabla printers.
        contadores: diccionario con las cuatro metric_key definidas arriba.
                    Cada valor puede ser numérico o un dict normalizado.
        fecha: timestamp común de la lectura. Si se omite, usa hora local
               del servidor en formato YYYY-MM-DD HH:MM:SS.
        source: origen de la lectura, normalmente SNMP.

    Returns:
        Cantidad de métricas guardadas.

    Los campos ausentes o None no se guardan. Nunca se inventan ceros.
    """
    if not isinstance(contadores, Mapping):
        raise TypeError("contadores debe ser un diccionario o Mapping")

    timestamp = fecha or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    guardadas = 0

    for metric_key, definicion in METRICAS_PRODUCCION.items():
        observacion = _normalizar_observacion(contadores.get(metric_key))
        if observacion is None:
            continue

        valor = observacion["valor"]
        oid = observacion["oid"]
        unidad = observacion["unidad"]
        calidad = observacion["calidad"]
        nombre = definicion["display_name"]
        categoria = definicion["category"]

        connection.execute(
            """
            INSERT INTO printer_metrics (
                printer_id, metric_key, display_name, category,
                value_numeric, value_text, unit, source,
                source_oid, quality, observed_at
            )
            VALUES (?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?)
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
                metric_key,
                nombre,
                categoria,
                valor,
                unidad,
                source,
                oid,
                calidad,
                timestamp,
            ),
        )

        actualizado = connection.execute(
            """
            UPDATE printer_metrics_history
            SET
                display_name = ?,
                category = ?,
                value_numeric = ?,
                value_text = NULL,
                unit = ?,
                quality = ?
            WHERE printer_id = ?
              AND metric_key = ?
              AND source = ?
              AND source_oid IS ?
              AND recorded_at = ?
            """,
            (
                nombre,
                categoria,
                valor,
                unidad,
                calidad,
                printer_id,
                metric_key,
                source,
                oid,
                timestamp,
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
                VALUES (?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?)
                """,
                (
                    printer_id,
                    metric_key,
                    nombre,
                    categoria,
                    valor,
                    unidad,
                    source,
                    oid,
                    calidad,
                    timestamp,
                ),
            )

        guardadas += 1

    return guardadas
