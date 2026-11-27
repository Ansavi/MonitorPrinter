
import json
from datetime import datetime

from app.database import get_connection


# ============================================================
# CONFIGURACION
# ============================================================

CAPABILITY_KEY = "print_color"
CAPABILITY_NAME = "Capacidad de impresion"
SOURCE_CLASSIFIER = "CAPABILITY_CLASSIFIER"

OID_COLORANT_TABLE = "1.3.6.1.2.1.43.12.1.1"


# ============================================================
# ANALISIS DE COLORANTES
# ============================================================

def analizar_colorantes(colorantes):
    """
    Clasifica la capacidad de impresion:

    BLACK solamente = MONOCROMATICA
    Cualquier colorante CMY = COLOR
    Sin datos o valores no concluyentes = SIN INFORMACION
    """

    if not colorantes:
        return {
            "clasificacion": "SIN INFORMACION",
            "confianza": 0.0,
            "evidencia": "SNMP_COLORANT_TABLE_EMPTY",
            "explicacion": (
                "El equipo no proporciono informacion de colorantes. "
                "Revisar el equipo y su configuracion SNMP."
            ),
            "colorantes": [],
        }

    valores = {
        str(valor).strip().lower()
        for valor in colorantes
        if valor is not None and str(valor).strip()
    }

    if not valores:
        return analizar_colorantes([])

    colorantes_color = {
        "cyan",
        "cian",
        "magenta",
        "yellow",
        "amarillo",
        "light cyan",
        "light magenta",
        "light yellow",
    }

    encontrados = sorted(
        valores.intersection(colorantes_color)
    )

    if encontrados:
        return {
            "clasificacion": "COLOR",
            "confianza": 1.0,
            "evidencia": "SNMP_COLORANT_TABLE",
            "explicacion": (
                "La tabla Printer-MIB informa colorantes "
                f"de impresion a color: {', '.join(encontrados)}."
            ),
            "colorantes": sorted(valores),
        }

    if valores == {"black"}:
        return {
            "clasificacion": "MONOCROMATICA",
            "confianza": 1.0,
            "evidencia": "SNMP_COLORANT_TABLE",
            "explicacion": (
                "La tabla Printer-MIB informa unicamente "
                "el colorante Black."
            ),
            "colorantes": ["black"],
        }

    return {
        "clasificacion": "SIN INFORMACION",
        "confianza": 0.0,
        "evidencia": "SNMP_COLORANT_TABLE_UNRECOGNIZED",
        "explicacion": (
            "Los valores recibidos no permiten identificar "
            "la capacidad de impresion."
        ),
        "colorantes": sorted(valores),
    }


# ============================================================
# OBTENER INFORMACION SNMP
# ============================================================

def obtener_datos_snmp(printer_id, discovery_run_id):
    prefijo = OID_COLORANT_TABLE + "."

    with get_connection() as connection:
        impresora = connection.execute(
            """
            SELECT id, marca, modelo
            FROM printers
            WHERE id = ?
            """,
            (printer_id,),
        ).fetchone()

        objetos = connection.execute(
            """
            SELECT oid, value_text
            FROM printer_discovery_objects
            WHERE printer_id = ?
              AND discovery_run_id = ?
              AND oid LIKE ?
            ORDER BY oid
            """,
            (
                printer_id,
                discovery_run_id,
                prefijo + "%",
            ),
        ).fetchall()

    if not impresora:
        raise ValueError(
            f"No existe la impresora con ID {printer_id}."
        )

    colorantes = []

    longitud_prefijo = len(
        OID_COLORANT_TABLE.split(".")
    )

    for objeto in objetos:
        partes = objeto["oid"].split(".")

        if len(partes) <= longitud_prefijo:
            continue

        try:
            columna = int(partes[longitud_prefijo])
        except (ValueError, IndexError):
            continue

        # Columna 4: descripción del colorante.
        if columna != 4:
            continue

        valor = objeto["value_text"]

        if valor is not None and str(valor).strip():
            colorantes.append(str(valor).strip())

    return {
        "marca": impresora["marca"],
        "modelo": impresora["modelo"],
        "colorantes": colorantes,
    }


# ============================================================
# GUARDAR CLASIFICACION
# ============================================================

def guardar_clasificacion(
    printer_id,
    clasificacion,
    confianza,
    evidencia,
    explicacion,
    colorantes,
):
    fecha = datetime.now().astimezone().isoformat(
        timespec="seconds"
    )

    detalles = {
        "confianza": confianza,
        "explicacion": explicacion,
        "colorantes_snmp": colorantes,
    }

    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO printer_capabilities (
                printer_id,
                capability_key,
                display_name,
                support_status,
                evidence_type,
                source,
                source_oid,
                details_json,
                last_seen,
                updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)

            ON CONFLICT (
                printer_id,
                capability_key,
                source
            )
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
                CAPABILITY_KEY,
                CAPABILITY_NAME,
                clasificacion,
                evidencia,
                SOURCE_CLASSIFIER,
                OID_COLORANT_TABLE,
                json.dumps(
                    detalles,
                    ensure_ascii=False,
                ),
                fecha,
                fecha,
            ),
        )

        connection.commit()


# ============================================================
# CLASIFICACION AUTOMATICA
# ============================================================

def clasificar_capacidad_impresion(
    printer_id,
    discovery_run_id,
):
    """
    Clasifica una impresora utilizando los colorantes
    obtenidos durante su descubrimiento SNMP.

    No realiza consultas externas ni interfiere con
    el descubrimiento principal.
    """

    datos = obtener_datos_snmp(
        printer_id,
        discovery_run_id,
    )

    resultado = analizar_colorantes(
        datos["colorantes"]
    )

    guardar_clasificacion(
        printer_id=printer_id,
        clasificacion=resultado["clasificacion"],
        confianza=resultado["confianza"],
        evidencia=resultado["evidencia"],
        explicacion=resultado["explicacion"],
        colorantes=resultado["colorantes"],
    )

    return {
        "exito": True,
        "clasificacion": resultado["clasificacion"],
        "origen": "SNMP",
        "confianza": resultado["confianza"],
        "colorantes": resultado["colorantes"],
        "explicacion": resultado["explicacion"],
    }
