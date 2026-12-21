import ipaddress
from contextlib import closing
from datetime import datetime, timedelta, timezone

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


ZONA_HORARIA_PERU = timezone(timedelta(hours=-5), name="PET")


def obtener_fecha_local():
    """Devuelve la fecha actual de Perú, sin depender de la zona del servidor."""
    return datetime.now(ZONA_HORARIA_PERU).date().isoformat()


def unidad_contador_comparable(unidad):
    """Solo acepta contadores cuya unidad representa páginas/impresiones."""
    texto = str(unidad or "").strip().lower()
    texto = texto.replace("á", "a").replace("é", "e").replace("í", "i")
    texto = texto.replace("ó", "o").replace("ú", "u")
    return texto in {
        "impresion", "impresiones", "hoja", "hojas", "pagina", "paginas",
        "page", "pages", "impression", "impressions", "sheets", "sheet",
    }


def lectura_calidad_valida(lectura):
    """Descarta lecturas marcadas explícitamente como fallidas o no confiables."""
    calidad = str(lectura.get("quality") or "").strip().lower()
    if not calidad:
        return True
    estados_invalidos = (
        "error", "fail", "timeout", "unavailable", "invalid", "no_data",
        "no data", "stale", "missing", "partial", "failed", "rechaz",
    )
    return not any(estado in calidad for estado in estados_invalidos)


def clave_contador(lectura):
    """Agrupa alias del mismo OID para impedir sumar dos veces un contador."""
    oid = str(lectura.get("source_oid") or "").strip().strip(".")
    if oid:
        return (lectura["printer_id"], "oid", oid)
    metric_key = str(lectura.get("metric_key") or "").strip().lower()
    metric_key = metric_key.replace(".", "_")
    return (lectura["printer_id"], "key", metric_key)



def calcular_diferencia_contador(lecturas, fecha_hoy):
    """
    Calcula las impresiones del día utilizando lecturas consecutivas.

    Solo acepta como referencia anterior una lectura registrada
    dentro de las 8 horas previas a la medianoche.

    Si la referencia anterior es demasiado antigua, utiliza
    la primera lectura válida del día como punto de partida.

    Los descensos del contador se consideran reinicios y no
    generan impresiones negativas.
    """
    validas = []

    for lectura in lecturas:
        if not lectura_calidad_valida(lectura):
            continue

        try:
            valor = float(lectura["value_numeric"])
        except (TypeError, ValueError, KeyError):
            continue

        if valor < 0:
            continue

        try:
            fecha_lectura = datetime.fromisoformat(
                str(lectura["recorded_at"]).replace("Z", "+00:00")
            )

            if fecha_lectura.tzinfo is None:
                fecha_lectura = fecha_lectura.replace(
                    tzinfo=ZONA_HORARIA_PERU
                )

        except (TypeError, ValueError, KeyError):
            continue

        copia = dict(lectura)
        copia["_valor"] = valor
        copia["_fecha_lectura"] = fecha_lectura
        validas.append(copia)

    validas.sort(key=lambda x: x["_fecha_lectura"])

    lecturas_hoy = [
        x for x in validas
        if x["_fecha_lectura"].date().isoformat() == fecha_hoy
    ]

    if not lecturas_hoy:
        return None

    inicio_dia = datetime.fromisoformat(
        f"{fecha_hoy}T00:00:00-05:00"
    )

    # Máxima antigüedad permitida para utilizar una referencia anterior.
    antiguedad_maxima = timedelta(hours=8)

    referencias_anteriores = [
        x for x in validas
        if (
            x["_fecha_lectura"] < inicio_dia
            and inicio_dia - x["_fecha_lectura"] <= antiguedad_maxima
        )
    ]

    tiene_referencia_medianoche = bool(referencias_anteriores)

    if tiene_referencia_medianoche:
        referencia = referencias_anteriores[-1]
        secuencia = [referencia] + lecturas_hoy
    else:
        # Sin referencia nocturna confiable: comenzar desde
        # la primera lectura válida del día.
        secuencia = lecturas_hoy

    if len(secuencia) < 2:
        return None

    total = 0.0
    reinicios = 0
    intervalos_validos = 0

    anterior = secuencia[0]

    for actual in secuencia[1:]:
        valor_anterior = anterior["_valor"]
        valor_actual = actual["_valor"]

        if valor_actual < valor_anterior:
            reinicios += 1
            anterior = actual
            continue

        total += valor_actual - valor_anterior
        intervalos_validos += 1
        anterior = actual

    if intervalos_validos == 0:
        return None

    return {
        "valor_inicial": secuencia[0]["_valor"],
        "valor_final": secuencia[-1]["_valor"],
        "impresiones": int(total) if total.is_integer() else total,
        "primera_lectura": secuencia[0]["recorded_at"],
        "ultima_lectura": secuencia[-1]["recorded_at"],
        "cantidad_lecturas": len(lecturas_hoy),
        "reinicios_detectados": reinicios,
        "cobertura": (
            "CON_REFERENCIA_DEL_DIA_ANTERIOR"
            if tiene_referencia_medianoche
            else "DESDE_PRIMERA_LECTURA"
        ),
    }




def _deduplicar_lecturas_por_oid(lecturas):
    """Conserva una lectura por impresora/OID/instante, priorizando la clave normalizada."""
    elegidas = {}
    for lectura in lecturas:
        if not lectura_calidad_valida(lectura):
            continue
        try:
            valor = float(lectura["value_numeric"])
        except (TypeError, ValueError, KeyError):
            continue
        if valor < 0:
            continue
        clave = (*clave_contador(lectura), str(lectura.get("recorded_at") or ""))
        metric_key = str(lectura.get("metric_key") or "")
        prioridad = (1 if "." not in metric_key else 0, 1 if lectura.get("quality") else 0)
        actual = elegidas.get(clave)
        if actual is None or prioridad > actual[0]:
            elegidas[clave] = (prioridad, lectura)
    return [item[1] for item in elegidas.values()]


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
    inicio_dia = f"{fecha_hoy}T00:00:00"
    fecha_anterior = (datetime.fromisoformat(fecha_hoy).date() - timedelta(days=1)).isoformat()

    # Se recupera la última lectura previa por contador y todas las lecturas del día.
    # La subconsulta NOT EXISTS evita recorrer todo el histórico en Python.
    filtro_calidad = """(
        h.quality IS NULL OR TRIM(h.quality) = '' OR
        (LOWER(h.quality) NOT LIKE '%error%' AND
         LOWER(h.quality) NOT LIKE '%fail%' AND
         LOWER(h.quality) NOT LIKE '%timeout%' AND
         LOWER(h.quality) NOT LIKE '%unavailable%' AND
         LOWER(h.quality) NOT LIKE '%invalid%' AND
         LOWER(h.quality) NOT LIKE '%no_data%' AND
         LOWER(h.quality) NOT LIKE '%no data%' AND
         LOWER(h.quality) NOT LIKE '%stale%' AND
         LOWER(h.quality) NOT LIKE '%missing%' AND
         LOWER(h.quality) NOT LIKE '%partial%' AND
         LOWER(h.quality) NOT LIKE '%rechaz%' AND
         LOWER(h.quality) NOT LIKE '%unreachable%')
    )"""

    columnas = """
        h.printer_id, p.nombre, p.ip, p.marca, p.modelo, p.sede,
        h.metric_key, h.display_name, h.category, h.value_numeric,
        h.value_text, h.unit, h.source, h.source_oid, h.quality,
        h.recorded_at
    """

    with closing(get_connection()) as connection:
        rows = connection.execute(
            f"""
            SELECT {columnas}
            FROM printer_metrics_history AS h
            INNER JOIN printers AS p ON p.id = h.printer_id
            WHERE h.metric_key LIKE 'marker_life_count_%'
              AND substr(h.recorded_at, 1, 10) = ?
              AND h.recorded_at < ?
              AND h.value_numeric IS NOT NULL
              AND {filtro_calidad}
              AND NOT EXISTS (
                  SELECT 1
                  FROM printer_metrics_history AS h2
                  WHERE h2.printer_id = h.printer_id
                    AND h2.metric_key = h.metric_key
                    AND substr(h2.recorded_at, 1, 10) = ?
                    AND h2.recorded_at < ?
                    AND h2.recorded_at > h.recorded_at
                    AND h2.value_numeric IS NOT NULL
                    AND (
                        h2.quality IS NULL OR TRIM(h2.quality) = '' OR
                        (LOWER(h2.quality) NOT LIKE '%error%' AND
                         LOWER(h2.quality) NOT LIKE '%fail%' AND
                         LOWER(h2.quality) NOT LIKE '%timeout%' AND
                         LOWER(h2.quality) NOT LIKE '%unavailable%' AND
                         LOWER(h2.quality) NOT LIKE '%invalid%' AND
                         LOWER(h2.quality) NOT LIKE '%no_data%' AND
                         LOWER(h2.quality) NOT LIKE '%no data%' AND
                         LOWER(h2.quality) NOT LIKE '%stale%' AND
                         LOWER(h2.quality) NOT LIKE '%missing%' AND
                         LOWER(h2.quality) NOT LIKE '%partial%' AND
                         LOWER(h2.quality) NOT LIKE '%rechaz%' AND
                         LOWER(h2.quality) NOT LIKE '%unreachable%')
                    )
              )
            UNION ALL
            SELECT {columnas}
            FROM printer_metrics_history AS h
            INNER JOIN printers AS p ON p.id = h.printer_id
            WHERE h.metric_key LIKE 'marker_life_count_%'
              AND substr(h.recorded_at,  1, 10) = ?
              AND h.value_numeric IS NOT NULL
              AND {filtro_calidad}
            ORDER BY printer_id, metric_key, recorded_at
            """,
            (fecha_anterior, inicio_dia, fecha_anterior, inicio_dia, fecha_hoy),
        ).fetchall()

    lecturas = [dict(row) for row in rows]
    lecturas = _deduplicar_lecturas_por_oid(lecturas)

    grupos = {}
    for lectura in lecturas:
        clave = clave_contador(lectura)
        grupos.setdefault(clave, []).append(lectura)

    contadores_calculados = []
    impresiones_generales = 0
    cantidad_contadores_calculados = 0
    lecturas_hoy_total = 0
    cobertura_completa = True

    for clave, historial in grupos.items():
        historial.sort(key=lambda x: str(x.get("recorded_at") or ""))
        primera = next(
            (x for x in historial if str(x.get("recorded_at", ""))[:10] == fecha_hoy),
            historial[0],
        )
        lecturas_hoy = [x for x in historial if str(x.get("recorded_at", ""))[:10] == fecha_hoy]
        lecturas_hoy_total += len(lecturas_hoy)

        contador = {
            "printer_id": primera["printer_id"],
            "nombre": primera["nombre"],
            "ip": primera["ip"],
            "marca": primera["marca"],
            "modelo": primera["modelo"],
            "sede": primera["sede"],
            "metric_key": primera["metric_key"],
            "display_name": primera["display_name"],
            "source_oid": primera["source_oid"],
            "unit": primera["unit"],
            "cantidad_lecturas": len(lecturas_hoy),
            "impresiones": None,
            "estado": "UNIDAD_NO_COMPARABLE",
        }

        if not unidad_contador_comparable(primera.get("unit")):
            contadores_calculados.append(contador)
            continue

        diferencia = calcular_diferencia_contador(historial, fecha_hoy)
        if diferencia is None:
            contador["estado"] = "SIN_INTERVALO_VALIDO"
        else:
            contador.update(diferencia)
            contador["estado"] = "CALCULADO"
            impresiones_generales += diferencia["impresiones"]
            cantidad_contadores_calculados += 1
            if diferencia["cobertura"] != "CON_REFERENCIA_DEL_DIA_ANTERIOR":
                cobertura_completa = False

        contadores_calculados.append(contador)

    if cantidad_contadores_calculados == 0:
        cobertura_completa = False

    return {
        "fecha": fecha_hoy,
        "zona_horaria": "America/Lima",
        "inicio_periodo": f"{fecha_hoy}T00:00:00-05:00",
        "fecha_referencia_anterior": fecha_anterior,
        "total_lecturas": lecturas_hoy_total,
        "total_contadores": len(contadores_calculados),
        "contadores_calculados": cantidad_contadores_calculados,
        "impresiones_generales": impresiones_generales,
        "impresiones_bn": None,
        "impresiones_color": None,
        "clasificacion_bn_color": "PENDIENTE_DE_IDENTIFICACION",
        "referencia_previa_disponible": cobertura_completa,
        "contadores": contadores_calculados,
        "lecturas": [x for x in lecturas if str(x.get("recorded_at", ""))[:10] == fecha_hoy],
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
