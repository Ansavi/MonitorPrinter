import asyncio
import ipaddress
from contextlib import closing
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, BackgroundTasks, HTTPException, status
from pydantic import BaseModel, Field, field_validator

from app.database import get_connection
from app.services.snmp_service import consultar_contadores
from app.services.supplies_service import consultar_suministros
from app.services.supplies_service import (
    CLASES_CONSUMIBLE,
    TIPOS_CONSUMIBLE,
    UNIDADES_SNMP,
)
from app.services.snmp_service import OID_MARKER_LIFE_COUNT, ordenar_indices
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


UMBRAL_BRECHA_SEGUNDOS = 40 * 60  # el monitor lee cada 5 a 15 min; mas de 40 min sin lectura = sin monitoreo
ZONA_LIMA = timezone(timedelta(hours=-5))


def _momento_lectura(texto):
    try:
        momento = datetime.fromisoformat(str(texto))
    except (TypeError, ValueError):
        return None
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=ZONA_LIMA)
    return momento


def calcular_diferencia_contador(lecturas, fecha_hoy):
    """
    Produccion de UN dia (00:00:00 a 24:00:00, hora de Peru) a partir de un
    contador acumulado.

    - Suma los incrementos entre lecturas consecutivas.
    - Si un intervalo cruza la medianoche, se reparte entre los dos dias en
      proporcion al tiempo. Con las lecturas de cierre y apertura que toma el
      monitor a las 23:59:45 y 00:00:02, el reparto es practicamente exacto.
    - Un intervalo de mas de 40 minutos es un periodo SIN MONITOREO: no se suma
      a ningun dia y se informa aparte en "sin_monitoreo".
    - Un descenso del contador se trata como reinicio y no suma.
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
        momento = _momento_lectura(lectura.get("recorded_at"))
        if momento is None:
            continue
        copia = dict(lectura)
        copia["_valor"] = valor
        copia["_t"] = momento
        validas.append(copia)

    validas.sort(key=lambda x: x["_t"])

    inicio = datetime.fromisoformat(fecha_hoy).replace(tzinfo=ZONA_LIMA)
    fin = inicio + timedelta(days=1)

    antes = [x for x in validas if x["_t"] < inicio]
    dentro = [x for x in validas if inicio <= x["_t"] < fin]
    despues = [x for x in validas if x["_t"] >= fin][:1]
    if not dentro:
        return None

    secuencia = ([antes[-1]] if antes else []) + dentro + despues
    if len(secuencia) < 2:
        return None

    total = 0.0
    sin_monitoreo = 0.0
    reinicios = 0
    intervalos_validos = 0

    for anterior, actual in zip(secuencia, secuencia[1:]):
        if actual["_valor"] < anterior["_valor"]:
            reinicios += 1
            continue

        duracion = (actual["_t"] - anterior["_t"]).total_seconds()
        solape = (min(actual["_t"], fin) - max(anterior["_t"], inicio)).total_seconds()
        if duracion <= 0 or solape <= 0:
            continue

        parte = (actual["_valor"] - anterior["_valor"]) * (solape / duracion)
        if duracion > UMBRAL_BRECHA_SEGUNDOS:
            sin_monitoreo += parte
        else:
            total += parte
            intervalos_validos += 1

    if intervalos_validos == 0:
        return None

    referencia_valida = bool(antes) and (
        (dentro[0]["_t"] - antes[-1]["_t"]).total_seconds() <= UMBRAL_BRECHA_SEGUNDOS
    )

    return {
        "valor_inicial": secuencia[0]["_valor"],
        "valor_final": secuencia[-1]["_valor"],
        "impresiones": int(round(total)),
        "sin_monitoreo": int(round(sin_monitoreo)),
        "primera_lectura": secuencia[0]["recorded_at"],
        "ultima_lectura": secuencia[-1]["recorded_at"],
        "cantidad_lecturas": len(dentro),
        "reinicios_detectados": reinicios,
        "cobertura": "CON_REFERENCIA_DEL_DIA_ANTERIOR" if referencia_valida else "DESDE_PRIMERA_LECTURA",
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
    # Ventana del dia + 1 hora del dia siguiente (para repartir el intervalo
    # que cruza la medianoche).
    fin_ventana = (
        datetime.fromisoformat(fecha_hoy) + timedelta(days=1, hours=1)
    ).strftime("%Y-%m-%dT%H:%M:%S")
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
        WHERE h.metric_key IN ({placeholders}) AND h.recorded_at >= ? AND h.recorded_at < ?
          AND h.value_numeric IS NOT NULL AND {filtro}
        ORDER BY printer_id, metric_key, recorded_at
    """
    params = (*metricas.keys(), inicio_dia, inicio_dia, *metricas.keys(), inicio_dia, fin_ventana)
    rows = [dict(r) for r in connection.execute(sql, params).fetchall()]
    grupos = {}
    for row in rows:
        key = (row["printer_id"], row["metric_key"], row.get("source_oid") or "")
        grupos.setdefault(key, []).append(row)
    acumulados = {value: 0 for value in metricas.values()}
    equipos = {value: set() for value in metricas.values()}
    calculados = {value: 0 for value in metricas.values()}
    cobertura = {value: True for value in metricas.values()}
    por_equipo = {}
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
        fila_equipo = por_equipo.setdefault(historial[-1]["printer_id"], {})
        fila_equipo[salida] = fila_equipo.get(salida, 0) + diferencia["impresiones"]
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
    resultado["por_equipo"] = {
        str(printer_id): valores for printer_id, valores in por_equipo.items()
    }
    resultado["produccion_bn"] = {
        "impresiones": resultado["impresiones_bn"], "copias": resultado["copias_bn"]
    }
    resultado["produccion_color"] = {
        "impresiones": resultado["impresiones_color"], "copias": resultado["copias_color"]
    }
    return resultado


_CACHE_DIARIO = {}  # dias -> (momento, respuesta); vigencia 2 minutos

_METRICAS_PRODUCCION = {
    "produccion_impresiones_bn": "impresiones_bn",
    "produccion_copias_bn": "copias_bn",
    "produccion_impresiones_color": "impresiones_color",
    "produccion_copias_color": "copias_color",
}


def calcular_produccion_rango(connection, dias):
    """
    Produccion de cada uno de los ultimos `dias` dias (00:00 a 24:00, hora de
    Peru) en UNA sola pasada por las lecturas guardadas.

    Usa las mismas reglas que calcular_diferencia_contador: los intervalos que
    cruzan la medianoche se reparten entre los dos dias, los de mas de 40 min
    son periodos sin monitoreo (no se suman) y un descenso es un reinicio.
    """
    hoy = datetime.fromisoformat(obtener_fecha_local()).date()
    primer_dia = hoy - timedelta(days=dias - 1)
    formato = "%Y-%m-%dT%H:%M:%S"
    desde = (datetime(primer_dia.year, primer_dia.month, primer_dia.day)
             - timedelta(hours=1)).strftime(formato)
    hasta = (datetime(hoy.year, hoy.month, hoy.day)
             + timedelta(days=1, hours=1)).strftime(formato)

    placeholders = ",".join("?" for _ in _METRICAS_PRODUCCION)
    filtro = """(h.quality IS NULL OR TRIM(h.quality) = '' OR
        (LOWER(h.quality) NOT LIKE '%error%' AND LOWER(h.quality) NOT LIKE '%fail%'
         AND LOWER(h.quality) NOT LIKE '%timeout%' AND LOWER(h.quality) NOT LIKE '%unavailable%'
         AND LOWER(h.quality) NOT LIKE '%invalid%' AND LOWER(h.quality) NOT LIKE '%partial%'
         AND LOWER(h.quality) NOT LIKE '%rechaz%' AND LOWER(h.quality) NOT LIKE '%unreachable%'))"""
    sql = f"""
        SELECT h.printer_id, h.metric_key, h.value_numeric, h.unit,
               h.source_oid, h.quality, h.recorded_at
        FROM printer_metrics_history h
        WHERE h.metric_key IN ({placeholders})
          AND h.recorded_at >= ? AND h.recorded_at < ?
          AND h.value_numeric IS NOT NULL AND {filtro}
        ORDER BY h.printer_id, h.metric_key, COALESCE(h.source_oid, ''), h.recorded_at
    """

    por_fecha = {}   # fecha -> {(printer_id, metric_key, oid): produccion del dia}
    unidades = {}    # (printer_id, metric_key, oid) -> unidad de la ultima lectura
    grupo_previo = None
    previo = None

    for fila in connection.execute(sql, (*_METRICAS_PRODUCCION, desde, hasta)):
        lectura = dict(fila)
        if not lectura_calidad_valida(lectura):
            continue
        momento = _momento_lectura(lectura["recorded_at"])
        if momento is None:
            continue
        valor = float(lectura["value_numeric"])
        grupo = (lectura["printer_id"], lectura["metric_key"], lectura["source_oid"] or "")

        if grupo != grupo_previo:
            grupo_previo = grupo
            previo = None
        unidades[grupo] = lectura["unit"]

        if previo is not None:
            t0, v0 = previo
            duracion = (momento - t0).total_seconds()
            if valor >= v0 and 0 < duracion <= UMBRAL_BRECHA_SEGUNDOS:
                incremento = valor - v0
                cursor = t0
                while cursor < momento:
                    local = cursor.astimezone(ZONA_LIMA)
                    manana = datetime(local.year, local.month, local.day, tzinfo=ZONA_LIMA) + timedelta(days=1)
                    fin_tramo = min(momento, manana)
                    parte = incremento * (fin_tramo - cursor).total_seconds() / duracion
                    fecha = local.date().isoformat()
                    acumulado = por_fecha.setdefault(fecha, {})
                    acumulado[grupo] = acumulado.get(grupo, 0.0) + parte
                    cursor = fin_tramo
        previo = (momento, valor)

    resultado = []
    for atras in range(dias - 1, -1, -1):
        fecha = (hoy - timedelta(days=atras)).isoformat()
        totales = {salida: None for salida in _METRICAS_PRODUCCION.values()}
        equipos = {salida: set() for salida in _METRICAS_PRODUCCION.values()}
        por_equipo = {}
        for (printer_id, metric_key, oid), produccion in por_fecha.get(fecha, {}).items():
            if not unidad_contador_comparable(unidades.get((printer_id, metric_key, oid))):
                continue
            salida = _METRICAS_PRODUCCION[metric_key]
            valor = int(round(produccion))
            totales[salida] = (totales[salida] or 0) + valor
            equipos[salida].add(printer_id)
            fila_equipo = por_equipo.setdefault(printer_id, {})
            fila_equipo[salida] = fila_equipo.get(salida, 0) + valor

        resultado.append({
            "fecha": fecha,
            "por_equipo": {str(pid): vals for pid, vals in por_equipo.items()},
            "copias_bn": totales["copias_bn"],
            "copias_color": totales["copias_color"],
            "impresiones_bn": totales["impresiones_bn"],
            "impresiones_color": totales["impresiones_color"],
            "equipos": max(len(e) for e in equipos.values()),
        })
    return resultado


@router.get("/historial/produccion-diaria")
def obtener_produccion_diaria(dias: int = 30):
    """
    Produccion de cada dia (00:00 a 24:00, hora de Peru): copias e impresiones,
    B/N y color, con el detalle por equipo. Un valor None significa que ese
    dia no hay lecturas suficientes. El resultado se guarda 2 minutos.
    """
    import time as _time

    dias = max(1, min(int(dias), 90))
    guardado = _CACHE_DIARIO.get(dias)
    if guardado and _time.monotonic() - guardado[0] < 120:
        return guardado[1]

    with closing(get_connection()) as connection:
        datos = calcular_produccion_rango(connection, dias)

    respuesta = {"exito": True, "dias": dias, "datos": datos}
    _CACHE_DIARIO[dias] = (_time.monotonic(), respuesta)
    return respuesta


@router.get("/historial/impresiones-hoy")
async def obtener_historial_impresiones_hoy():
    fecha_hoy = obtener_fecha_local()

    # El muestreo SNMP de producción lo hace el monitor en segundo plano
    # (cada 15 min). Aquí solo se lee lo ya guardado: abrir el dashboard
    # no genera tráfico SNMP.
    with closing(get_connection()) as connection:
        ids_impresoras = [
            row["id"] for row in connection.execute(
                "SELECT id FROM printers ORDER BY id"
            ).fetchall()
        ]

    resultados_muestreo = []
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
        "por_equipo": produccion.get("por_equipo", {}),
        "produccion_color": produccion["produccion_color"],
        "detalle_produccion": {k: v for k, v in produccion.items() if k not in ("produccion_bn", "produccion_color", "por_equipo")},
        "clasificacion_bn_color": "IDENTIFICACION_POR_OID_DE_FABRICANTE",
        "referencia_previa_disponible": cobertura_completa,
        "equipos_total": len(ids_impresoras),
        "copias_total": (
            produccion["copias_bn"] + produccion["copias_color"]
            if produccion["copias_bn"] is not None
            and produccion["copias_color"] is not None else None
        ),
        "impresiones_total": (
            produccion["impresiones_bn"] + produccion["impresiones_color"]
            if produccion["impresiones_bn"] is not None
            and produccion["impresiones_color"] is not None else None
        ),
        "equipos_con_desglose": max(
            produccion[f"{campo}_equipos"]
            for campo in (
                "impresiones_bn", "copias_bn",
                "impresiones_color", "copias_color",
            )
        ),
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


# ----------------------------------------------------------------------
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

        # Contador general del perfil del fabricante (si el equipo tiene uno).
        perfil = connection.execute(
            """
            SELECT value_numeric, unit, source_oid, observed_at
            FROM printer_metrics
            WHERE printer_id = ?
              AND metric_key = 'contador_general_perfil'
              AND value_numeric IS NOT NULL
            ORDER BY observed_at DESC
            LIMIT 1
            """,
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

    # Si el equipo tiene perfil de fabricante, su contador general (validado
    # contra el panel del equipo) reemplaza al estandar, que en algunos
    # fabricantes cuenta de mas.
    if perfil:
        detalles = [{
            "indice": "1",
            "contador": _entero_si_corresponde(perfil["value_numeric"]),
            "unidad_codigo": None,
            "unidad": perfil["unit"] or "hojas",
            "origen": "Perfil del fabricante",
            "oid_contador": perfil["source_oid"],
            "oid_unidad": None,
            "observado_en": perfil["observed_at"],
        }]
        vistos = {perfil["source_oid"] or "perfil": perfil}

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


@router.get("/{printer_id}/contadores")
async def obtener_contadores(printer_id: int, en_vivo: bool = False):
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

    if not en_vivo:
        return {
            "impresora": dict(printer),
            "contadores": leer_contadores_desde_bd(printer_id, printer),
        }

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
async def obtener_suministros(printer_id: int, en_vivo: bool = False):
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

    if not en_vivo:
        return {
            "impresora": dict(printer),
            "suministros": leer_suministros_desde_bd(printer_id, printer),
        }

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
