
import ipaddress
from contextlib import closing
from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, HTTPException, status
from pydantic import BaseModel, Field, field_validator

from app.database import get_connection
from app.services.snmp_service import consultar_contadores
from app.services.supplies_service import consultar_suministros
from app.services.discovery_service import descubrir_impresora


router = APIRouter(
    prefix="/api/impresoras",
    tags=["Impresoras"]
)


class PrinterData(BaseModel):
    nombre: str = Field(min_length=2, max_length=100)
    ip: str
    marca: str = Field(min_length=2, max_length=50)
    modelo: str = Field(min_length=1, max_length=100)
    sede: str = Field(min_length=2, max_length=100)
    ubicacion: str = Field(min_length=2, max_length=150)
    numero_serie: str | None = Field(default=None, max_length=100)
    mac: str | None = Field(default=None, max_length=50)

    @field_validator(
        "nombre",
        "marca",
        "modelo",
        "sede",
        "ubicacion",
    )
    @classmethod
    def limpiar_texto(cls, value):
        value = value.strip()

        if not value:
            raise ValueError(
                "Este campo no puede estar vacío"
            )

        return value

    @field_validator("numero_serie", "mac")
    @classmethod
    def limpiar_identificacion(cls, value):
        if value is None:
            return None

        value = value.strip()

        return value if value else None

    @field_validator("ip")
    @classmethod
    def validar_ip(cls, value):
        value = value.strip()

        try:
            ipaddress.ip_address(value)
        except ValueError:
            raise ValueError(
                "La dirección IP no es válida"
            )

        return value


async def ejecutar_descubrimiento_inicial(printer_id):
    try:
        resultado = await descubrir_impresora(
            printer_id
        )

        print(
            f"[REGISTRO] Descubrimiento inicial "
            f"de impresora {printer_id}: "
            f"{resultado.get('estado')}"
        )

    except Exception as error:
        print(
            f"[REGISTRO] Error en descubrimiento inicial "
            f"de impresora {printer_id}: {error}"
        )


def obtener_fecha_local():
    """
    Utiliza la zona horaria configurada en Windows.
    El equipo servidor debe tener configurada la hora de Perú.
    """
    return datetime.now().astimezone().date().isoformat()


def calcular_diferencia_contador(lecturas):
    """
    Calcula la diferencia entre la primera y última lectura
    de un mismo contador durante el día.

    No calcula diferencias negativas.
    No utiliza contadores con menos de dos lecturas.
    """

    if len(lecturas) < 2:
        return None

    primera = lecturas[0]
    ultima = lecturas[-1]

    try:
        valor_inicial = float(primera["value_numeric"])
        valor_final = float(ultima["value_numeric"])
    except (TypeError, ValueError):
        return None

    if valor_inicial < 0 or valor_final < 0:
        return None

    diferencia = valor_final - valor_inicial

    if diferencia < 0:
        return None

    return {
        "valor_inicial": valor_inicial,
        "valor_final": valor_final,
        "impresiones": diferencia,
        "primera_lectura": primera["recorded_at"],
        "ultima_lectura": ultima["recorded_at"],
        "cantidad_lecturas": len(lecturas),
    }


@router.get("")
def listar_impresoras():
    with closing(get_connection()) as connection:
        rows = connection.execute(
            """
            SELECT *
            FROM printers
            ORDER BY nombre
            """
        ).fetchall()

    return [
        dict(row)
        for row in rows
    ]


@router.get("/historial/impresiones-hoy")
def obtener_historial_impresiones_hoy():

    fecha_hoy = obtener_fecha_local()

    with closing(get_connection()) as connection:
        rows = connection.execute(
            """
            SELECT
                h.printer_id,
                p.nombre,
                p.ip,
                p.marca,
                p.modelo,
                p.sede,
                h.metric_key,
                h.display_name,
                h.category,
                h.value_numeric,
                h.value_text,
                h.unit,
                h.source,
                h.source_oid,
                h.quality,
                h.recorded_at
            FROM printer_metrics_history AS h
            INNER JOIN printers AS p
                ON p.id = h.printer_id
            WHERE h.metric_key LIKE 'marker_life_count_%'
              AND substr(h.recorded_at, 1, 10) = ?
              AND h.value_numeric IS NOT NULL
            ORDER BY
                h.printer_id,
                h.metric_key,
                h.recorded_at
            """,
            (fecha_hoy,),
        ).fetchall()

    lecturas = [
        dict(row)
        for row in rows
    ]

    # Agrupar las lecturas por impresora y contador.
    grupos = {}

    for lectura in lecturas:
        clave = (
            lectura["printer_id"],
            lectura["metric_key"],
        )

        grupos.setdefault(clave, []).append(lectura)

    contadores_calculados = []
    impresiones_generales = 0
    cantidad_contadores_calculados = 0

    for (printer_id, metric_key), historial in grupos.items():

        diferencia = calcular_diferencia_contador(
            historial
        )

        primera = historial[0]

        contador = {
            "printer_id": printer_id,
            "nombre": primera["nombre"],
            "ip": primera["ip"],
            "marca": primera["marca"],
            "modelo": primera["modelo"],
            "sede": primera["sede"],
            "metric_key": metric_key,
            "display_name": primera["display_name"],
            "source_oid": primera["source_oid"],
            "unit": primera["unit"],
            "cantidad_lecturas": len(historial),
            "impresiones": None,
            "estado": "SIN_LECTURAS_SUFICIENTES",
        }

        if diferencia is not None:
            contador.update(diferencia)
            contador["estado"] = "CALCULADO"

            impresiones_generales += diferencia["impresiones"]
            cantidad_contadores_calculados += 1

        contadores_calculados.append(contador)

    return {
        "fecha": fecha_hoy,
        "zona_horaria": "LOCAL_SERVIDOR",
        "total_lecturas": len(lecturas),
        "total_contadores": len(contadores_calculados),
        "contadores_calculados": cantidad_contadores_calculados,
        "impresiones_generales": impresiones_generales,
        "impresiones_bn": None,
        "impresiones_color": None,
        "clasificacion_bn_color": "PENDIENTE_DE_IDENTIFICACION",
        "contadores": contadores_calculados,
        "lecturas": lecturas,
    }


@router.post("", status_code=status.HTTP_201_CREATED)
def registrar_impresora(
    printer: PrinterData,
    background_tasks: BackgroundTasks,
):
    try:
        with closing(get_connection()) as connection:
            cursor = connection.execute(
                """
                INSERT INTO printers (
                    nombre,
                    ip,
                    marca,
                    modelo,
                    sede,
                    ubicacion,
                    numero_serie,
                    mac
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    printer.nombre,
                    printer.ip,
                    printer.marca,
                    printer.modelo,
                    printer.sede,
                    printer.ubicacion,
                    printer.numero_serie,
                    printer.mac,
                ),
            )

            printer_id = cursor.lastrowid

            connection.commit()

    except Exception as error:
        if "UNIQUE constraint failed" in str(error):
            raise HTTPException(
                status_code=409,
                detail=(
                    "Ya existe una impresora registrada "
                    "con esa IP"
                ),
            )

        raise

    background_tasks.add_task(
        ejecutar_descubrimiento_inicial,
        printer_id,
    )

    return {
        "mensaje": "Impresora registrada correctamente",
        "impresora": {
            **printer.model_dump(),
            "id": printer_id,
            "estado": "PENDIENTE",
        },
        "descubrimiento": (
            "Iniciado automáticamente en segundo plano"
        ),
    }


@router.put("/{printer_id}")
def actualizar_impresora(
    printer_id: int,
    printer: PrinterData,
):
    with closing(get_connection()) as connection:
        cursor = connection.execute(
            """
            UPDATE printers
            SET nombre = ?,
                ip = ?,
                marca = ?,
                modelo = ?,
                sede = ?,
                ubicacion = ?,
                numero_serie = ?,
                mac = ?
            WHERE id = ?
            """,
            (
                printer.nombre,
                printer.ip,
                printer.marca,
                printer.modelo,
                printer.sede,
                printer.ubicacion,
                printer.numero_serie,
                printer.mac,
                printer_id,
            ),
        )

        if cursor.rowcount == 0:
            raise HTTPException(
                status_code=404,
                detail="No se encontró la impresora",
            )

        connection.commit()

    return {
        "mensaje": "Impresora actualizada correctamente"
    }


@router.delete("/{printer_id}")
def eliminar_impresora(printer_id: int):
    with closing(get_connection()) as connection:
        cursor = connection.execute(
            """
            DELETE FROM printers
            WHERE id = ?
            """,
            (printer_id,),
        )

        if cursor.rowcount == 0:
            raise HTTPException(
                status_code=404,
                detail="No se encontró la impresora",
            )

        connection.commit()

    return {
        "mensaje": "Impresora eliminada correctamente"
    }


@router.get("/{printer_id}/contadores")
async def obtener_contadores(printer_id: int):
    with closing(get_connection()) as connection:
        printer = connection.execute(
            """
            SELECT
                id,
                nombre,
                ip,
                marca,
                modelo,
                sede,
                ubicacion,
                numero_serie,
                mac
            FROM printers
            WHERE id = ?
            """,
            (printer_id,),
        ).fetchone()

    if printer is None:
        raise HTTPException(
            status_code=404,
            detail="No se encontró la impresora",
        )

    resultado = await consultar_contadores(
        printer["ip"],
        printer["marca"],
        printer["modelo"],
    )

    return {
        "impresora": dict(printer),
        "contadores": resultado,
    }


@router.get("/{printer_id}/suministros")
async def obtener_suministros(printer_id: int):
    with closing(get_connection()) as connection:
        printer = connection.execute(
            """
            SELECT
                id,
                nombre,
                ip,
                marca,
                modelo,
                sede,
                ubicacion,
                numero_serie,
                mac
            FROM printers
            WHERE id = ?
            """,
            (printer_id,),
        ).fetchone()

    if printer is None:
        raise HTTPException(
            status_code=404,
            detail="No se encontró la impresora",
        )

    resultado = await consultar_suministros(
        printer["ip"],
        printer["marca"],
        printer["modelo"],
    )

    return {
        "impresora": dict(printer),
        "suministros": resultado,
    }


@router.post("/{printer_id}/descubrir")
async def ejecutar_descubrimiento_manual(printer_id: int):
    with closing(get_connection()) as connection:
        printer = connection.execute(
            """
            SELECT id
            FROM printers
            WHERE id = ?
            """,
            (printer_id,),
        ).fetchone()

    if printer is None:
        raise HTTPException(
            status_code=404,
            detail="No se encontró la impresora",
        )

    try:
        return await descubrir_impresora(
            printer_id
        )

    except Exception as error:
        raise HTTPException(
            status_code=500,
            detail=str(error),
        )
