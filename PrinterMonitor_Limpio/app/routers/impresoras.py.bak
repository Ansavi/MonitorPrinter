import asyncio
import ipaddress
from contextlib import closing
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, BackgroundTasks, HTTPException, status
from pydantic import BaseModel, Field, field_validator

from app.database import get_connection
from app.services.snmp_service import consultar_contadores
from app.services.supplies_service import consultar_suministros
from app.services.discovery_service import descubrir_impresora, registrar_contadores_produccion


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
    Suma incrementos entre lecturas consecutivas del mismo contador.
    Un descenso se trata como reinicio: no suma ese intervalo y toma el nuevo
    valor como referencia para el siguiente intervalo.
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
        copia = dict(lectura)
        copia["_valor"] = valor
        validas.append(copia)

    validas.sort(key=lambda x: str(x.get("recorded_at") or ""))
    lecturas_hoy = [x for x in validas if str(x.get("recorded_at", ""))[:10] == fecha_hoy]
    if not lecturas_hoy:
        return None

    # Las lecturas previas solo aportan una referencia; nunca se suman como actividad del día.
    anteriores = [x for x in validas if str(x.get("recorded_at", ""))[:10] < fecha_hoy]
    tiene_referencia_medianoche = bool(anteriores)
    secuencia = ([anteriores[-1]] if anteriores else []) + lecturas_hoy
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
        "cobertura": "CON_REFERENCIA_DEL_DIA_ANTERIOR" if tiene_referencia_medianoche else "DESDE_PRIMERA_LECTURA",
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


def obtener_resumen_produccion_diaria(connection, fecha_hoy):
    """Calcula deltas diarios de contadores semánticos, sin usar acumulados como producción."""
    inicio_dia = f"{fecha_hoy}T00:00:00"
    metricas = {
        "produccion_impresiones_bn": "impresiones_bn",
        "produccion_copias_bn": "copias_bn",
        "produccion_impresiones_color": "impresiones_color",
        "produccion_copias_color": "copias_color",
    }
    placeholders = ",".join("?" for _ in metricas)
    filtro = """(h.quality IS NULL OR TRIM(h.quality) = '' OR
        (LOWER(h.quality) NOT LIKE '%error%' AND LOWER(h.quality) NOT LIKE '%fail%'
         AND LOWER(h.quality) NOT LIKE '%timeout%' AND LOWER(h.quality) NOT LIKE '%unavailable%'
         AND LOWER(h.quality) NOT LIKE '%invalid%' AND LOWER(h.quality) NOT LIKE '%partial%'
         AND LOWER(h.quality) NOT LIKE '%rechaz%' AND LOWER(h.quality) NOT LIKE '%unreachable%'))"""
    columnas = "h.printer_id, h.metric_key, h.value_numeric, h.unit, h.source_oid, h.quality, h.recorded_at"
    sql = f"""
        SELECT {columnas}
        FROM printer_metrics_history h
        WHERE h.metric_key IN ({placeholders}) AND h.recorded_at < ?
          AND h.value_numeric IS NOT NULL AND {filtro}
          AND NOT EXISTS (
            SELECT 1 FROM printer_metrics_history h2
            WHERE h2.printer_id=h.printer_id AND h2.metric_key=h.metric_key
              AND COALESCE(h2.source_oid,'')=COALESCE(h.source_oid,'')
              AND h2.recorded_at < ? AND h2.recorded_at > h.recorded_at
              AND h2.value_numeric IS NOT NULL
              AND (h2.quality IS NULL OR TRIM(h2.quality)='' OR
                (LOWER(h2.quality) NOT LIKE '%error%' AND LOWER(h2.quality) NOT LIKE '%fail%'
                 AND LOWER(h2.quality) NOT LIKE '%timeout%' AND LOWER(h2.quality) NOT LIKE '%unavailable%'
                 AND LOWER(h2.quality) NOT LIKE '%invalid%' AND LOWER(h2.quality) NOT LIKE '%partial%'
                 AND LOWER(h2.quality) NOT LIKE '%rechaz%' AND LOWER(h2.quality) NOT LIKE '%unreachable%'))
          )
        UNION ALL
        SELECT {columnas}
        FROM printer_metrics_history h
        WHERE h.metric_key IN ({placeholders}) AND substr(h.recorded_at,1,10)=?
          AND h.value_numeric IS NOT NULL AND {filtro}
        ORDER BY printer_id, metric_key, recorded_at
    """
    params = (*metricas.keys(), inicio_dia, inicio_dia, *metricas.keys(), fecha_hoy)
    rows = [dict(r) for r in connection.execute(sql, params).fetchall()]
    grupos = {}
    for row in rows:
        key = (row["printer_id"], row["metric_key"], row.get("source_oid") or "")
        grupos.setdefault(key, []).append(row)
    acumulados = {value: 0 for value in metricas.values()}
    equipos = {value: set() for value in metricas.values()}
    calculados = {value: 0 for value in metricas.values()}
    cobertura = {value: True for value in metricas.values()}
    for (_, metric_key, _), historial in grupos.items():
        salida = metricas[metric_key]
        diferencia = calcular_diferencia_contador(historial, fecha_hoy)
        if diferencia is None:
            cobertura[salida] = False
            continue
        if not unidad_contador_comparable(historial[-1].get("unit")):
            cobertura[salida] = False
            continue
        acumulados[salida] += diferencia["impresiones"]
        equipos[salida].add(historial[-1]["printer_id"])
        calculados[salida] += 1
        if diferencia["cobertura"] != "CON_REFERENCIA_DEL_DIA_ANTERIOR":
            cobertura[salida] = False
    resultado = {}
    for salida in acumulados:
        resultado[salida] = acumulados[salida] if calculados[salida] else None
        resultado[salida + "_equipos"] = len(equipos[salida])
        resultado[salida + "_contadores"] = calculados[salida]
        resultado[salida + "_cobertura_completa"] = bool(calculados[salida] and cobertura[salida])
    resultado["produccion_bn"] = {
        "impresiones": resultado["impresiones_bn"], "copias": resultado["copias_bn"]
    }
    resultado["produccion_color"] = {
        "impresiones": resultado["impresiones_color"], "copias": resultado["copias_color"]
    }
    return resultado


@router.get("/historial/impresiones-hoy")
async def obtener_historial_impresiones_hoy():
    fecha_hoy = obtener_fecha_local()

    # Captura una muestra por minuto en los fabricantes con OID de producción
    # validados. Los errores individuales no bloquean el dashboard.
    with closing(get_connection()) as connection:
        ids_impresoras = [
            row["id"] for row in connection.execute(
                "SELECT id FROM printers ORDER BY id"
            ).fetchall()
        ]

    resultados_muestreo = await asyncio.gather(
        *(registrar_contadores_produccion(printer_id) for printer_id in ids_impresoras),
        return_exceptions=True,
    )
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

    with closing(get_connection()) as connection:
        produccion = obtener_resumen_produccion_diaria(connection, fecha_hoy)

    return {
        "fecha": fecha_hoy,
        "zona_horaria": "America/Lima",
        "inicio_periodo": f"{fecha_hoy}T00:00:00-05:00",
        "fecha_referencia_anterior": fecha_anterior,
        "total_lecturas": lecturas_hoy_total,
        "total_contadores": len(contadores_calculados),
        "contadores_calculados": cantidad_contadores_calculados,
        "impresiones_generales": impresiones_generales,
        "impresiones_bn": produccion["impresiones_bn"],
        "copias_bn": produccion["copias_bn"],
        "impresiones_color": produccion["impresiones_color"],
        "copias_color": produccion["copias_color"],
        "produccion_bn": produccion["produccion_bn"],
        "produccion_color": produccion["produccion_color"],
        "detalle_produccion": {k: v for k, v in produccion.items() if k not in ("produccion_bn", "produccion_color")},
        "clasificacion_bn_color": "IDENTIFICACION_POR_OID_DE_FABRICANTE",
        "referencia_previa_disponible": cobertura_completa,
        "impresoras_consultadas_produccion": len(ids_impresoras),
        "muestreos_produccion_con_error": sum(
            1 for resultado in resultados_muestreo
            if isinstance(resultado, Exception)
        ),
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

    resultado, produccion = await asyncio.gather(
        consultar_contadores(
            printer["ip"],
            printer["marca"],
            printer["modelo"],
        ),
        registrar_contadores_produccion(printer_id),
        return_exceptions=True,
    )

    if isinstance(resultado, Exception):
        resultado = {"exito": False, "error": str(resultado)}
    if isinstance(produccion, Exception):
        produccion = {"exito": False, "error": str(produccion)}

    return {
        "impresora": dict(printer),
        "contadores": resultado,
        "produccion": produccion,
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
