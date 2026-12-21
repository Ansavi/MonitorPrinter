
import asyncio
import math
from datetime import datetime
from contextlib import closing

from app.database import get_connection
from app.services.snmp_service import (
    snmp_get,
    OID_SYS_DESCR,
    consultar_contadores,
)
from app.services.discovery_service import (
    descubrir_impresora,
    registrar_contadores_produccion,
    registrar_suministros,
)
from app.services.perfiles_service import registrar_perfiles_impresoras


INTERVALO_COMPROBACION = 60
INTERVALO_DESCUBRIMIENTO_HORAS = 6
INTERVALO_CONTADORES = 300  # 5 minutos
INTERVALO_PRODUCCION = 900  # 15 minutos: copias/impresiones B/N y color
INTERVALO_SUMINISTROS = 600  # 10 minutos: toner y suministros

MAX_CONCURRENTES = 20
SNMP_TIMEOUT_MONITOR = 3
SNMP_RETRIES_MONITOR = 1


def fecha_local():
    """
    Obtiene la fecha y hora local configurada en Windows.
    No requiere tzdata ni ZoneInfo.
    """
    return datetime.now().astimezone().isoformat(timespec="seconds")


def obtener_campo(registro, campo, predeterminado=""):
    try:
        return (
            registro[campo]
            if campo in registro.keys()
            else predeterminado
        )
    except (AttributeError, KeyError, TypeError):
        return predeterminado


def normalizar_indice_contador(indice):
    """
    Normaliza el índice SNMP para que el mismo índice siempre
    produzca la misma metric_key.

    Ejemplos:
        "1.1"       -> "1_1"
        (1, 1)      -> "1_1"
        ["1", "1"]  -> "1_1"
    """
    if isinstance(indice, (list, tuple)):
        partes = [str(parte).replace(".", "_") for parte in indice]
        return "_".join(partes)

    return str(indice).replace(".", "_")


async def comprobar_impresora(ip):
    resultado = await snmp_get(
        ip,
        OID_SYS_DESCR,
        timeout=SNMP_TIMEOUT_MONITOR,
        retries=SNMP_RETRIES_MONITOR,
    )

    return bool(resultado.get("exito"))


async def comprobar_impresoras():
    with closing(get_connection()) as connection:
        impresoras = connection.execute(
            "SELECT id, ip FROM printers"
        ).fetchall()

    if not impresoras:
        return []

    semaforo = asyncio.Semaphore(MAX_CONCURRENTES)

    async def comprobar_limitado(impresora):
        async with semaforo:
            try:
                online = await comprobar_impresora(
                    impresora["ip"]
                )

                return (
                    impresora["id"],
                    "ONLINE" if online else "OFFLINE",
                )

            except asyncio.CancelledError:
                raise

            except Exception:
                return impresora["id"], "OFFLINE"

    resultados = await asyncio.gather(*[
        comprobar_limitado(impresora)
        for impresora in impresoras
    ])

    fecha = fecha_local()

    with closing(get_connection()) as connection:
        connection.executemany(
            """
            UPDATE printers
            SET estado = ?, ultima_comprobacion = ?
            WHERE id = ?
            """,
            [
                (estado, fecha, printer_id)
                for printer_id, estado in resultados
            ],
        )

        connection.commit()

    print(
        f"[MONITOREO] {len(resultados)} impresoras comprobadas. "
        f"Fecha: {fecha}"
    )

    return resultados


async def registrar_contadores_impresora(impresora):
    printer_id = impresora["id"]
    ip = impresora["ip"]

    marca = obtener_campo(impresora, "marca")
    modelo = obtener_campo(impresora, "modelo")

    try:
        resultado = await consultar_contadores(
            ip,
            marca,
            modelo,
        )

        if not resultado or not resultado.get("exito"):
            print(
                f"[CONTADORES] Impresora {printer_id}: "
                "no se pudieron obtener contadores."
            )
            return 0

        detalles = resultado.get("detalle_contadores") or []

        if not detalles:
            return 0

        fecha = fecha_local()

        registros_actuales = []
        registros_historicos = []

        for detalle in detalles:
            indice = detalle.get("indice")
            contador = detalle.get("contador")

            if indice is None or contador is None:
                continue

            try:
                valor = float(contador)
            except (TypeError, ValueError):
                continue

            if not math.isfinite(valor) or valor < 0:
                continue

            sufijo = normalizar_indice_contador(indice)
            metric_key = f"marker_life_count_{sufijo}"

            unidad = detalle.get("unidad")
            oid = detalle.get("oid_contador")

            registro = (
                printer_id,
                metric_key,
                "Contador acumulado del marcador",
                "impresion",
                valor,
                None,
                unidad,
                "SNMP",
                oid,
                "OBSERVADO",
                fecha,
            )

            registros_actuales.append(registro)
            registros_historicos.append(registro)

        if not registros_actuales:
            return 0

        with closing(get_connection()) as connection:

            # Un contador acumulado no vuelve a 0: esa lectura es invalida.
            from app.services.plausibilidad import filtrar_lecturas_cero_invalidas
            registros_actuales = filtrar_lecturas_cero_invalidas(connection, registros_actuales)
            registros_historicos = filtrar_lecturas_cero_invalidas(connection, registros_historicos)
            if not registros_actuales:
                return 0

            connection.executemany(
                """
                INSERT INTO printer_metrics (
                    printer_id,
                    metric_key,
                    display_name,
                    category,
                    value_numeric,
                    value_text,
                    unit,
                    source,
                    source_oid,
                    quality,
                    observed_at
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
                registros_actuales,
            )

            connection.executemany(
                """
                INSERT INTO printer_metrics_history (
                    printer_id,
                    metric_key,
                    display_name,
                    category,
                    value_numeric,
                    value_text,
                    unit,
                    source,
                    source_oid,
                    quality,
                    recorded_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                registros_historicos,
            )

            connection.commit()

        print(
            f"[CONTADORES] Impresora {printer_id}: "
            f"{len(registros_actuales)} contadores registrados. "
            f"Fecha: {fecha}"
        )

        return len(registros_actuales)

    except asyncio.CancelledError:
        raise

    except Exception as error:
        print(
            f"[CONTADORES] Error en impresora "
            f"{printer_id}: {error}"
        )

        return 0


async def registrar_contadores_impresoras():
    with closing(get_connection()) as connection:
        impresoras = connection.execute(
            """
            SELECT *
            FROM printers
            WHERE estado = 'ONLINE'
            """
        ).fetchall()

    if not impresoras:
        print(
            "[CONTADORES] No hay impresoras ONLINE para consultar."
        )
        return

    semaforo = asyncio.Semaphore(MAX_CONCURRENTES)

    async def consultar_limitado(impresora):
        async with semaforo:
            return await registrar_contadores_impresora(
                impresora
            )

    resultados = await asyncio.gather(*[
        consultar_limitado(impresora)
        for impresora in impresoras
    ])

    total = sum(resultados)

    print(
        f"[CONTADORES] Ciclo finalizado. "
        f"{len(impresoras)} impresoras consultadas; "
        f"{total} lecturas registradas."
    )


async def registrar_produccion_impresoras():
    """
    Muestrea los contadores de producción (B/N y color) en segundo plano.
    Antes solo se guardaban al abrir el dashboard, lo que dejaba huecos
    en el cálculo diario. Los equipos sin OID de producción validado se
    omiten solos (la función devuelve un motivo y no guarda nada).
    """
    with closing(get_connection()) as connection:
        ids = [
            fila["id"] for fila in connection.execute(
                "SELECT id FROM printers WHERE estado = 'ONLINE'"
            ).fetchall()
        ]

    semaforo = asyncio.Semaphore(MAX_CONCURRENTES)

    async def muestrear(printer_id):
        async with semaforo:
            try:
                return await registrar_contadores_produccion(printer_id)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                print(f"[PRODUCCION] Error en impresora {printer_id}: {error}")
                return None

    await asyncio.gather(*[muestrear(i) for i in ids])
    print(f"[PRODUCCION] Muestreo finalizado ({len(ids)} impresoras ONLINE).")


async def registrar_suministros_impresoras():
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


def calcular_esperas_corte(ahora_pe):
    """
    Devuelve (segundos hasta el cierre, medianoche, momento de apertura).
    El cierre es 15 s antes de la medianoche y la apertura 2 s despues.
    """
    from datetime import timedelta

    medianoche = (ahora_pe + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    cierre = medianoche - timedelta(seconds=15)
    apertura = medianoche + timedelta(seconds=2)
    return max(0.0, (cierre - ahora_pe).total_seconds()), medianoche, apertura


async def lectura_de_corte(etiqueta):
    """Lee contadores y produccion de todos los equipos (cierre o apertura del dia)."""
    tareas = [registrar_contadores_impresoras(), registrar_produccion_impresoras()]
    if "registrar_perfiles_impresoras" in globals():
        tareas.append(registrar_perfiles_impresoras())

    resultados = await asyncio.gather(*tareas, return_exceptions=True)
    errores = [r for r in resultados if isinstance(r, Exception)]
    print(f"[CORTE] Lectura de {etiqueta} finalizada ({len(errores)} error(es)).")


async def tarea_corte_medianoche():
    """
    Corte diario de contadores: 00:00:01 a 24:00:00 (hora de Peru).
    Lee todos los equipos 15 s antes y 2 s despues de la medianoche, para que
    el consumo de cada dia quede separado con precision.
    """
    from datetime import datetime, timedelta, timezone

    zona = timezone(timedelta(hours=-5))

    while True:
        espera, medianoche, apertura = calcular_esperas_corte(datetime.now(zona))
        await asyncio.sleep(espera)
        await lectura_de_corte("cierre del día")

        restante = (apertura - datetime.now(zona)).total_seconds()
        if restante > 0:
            await asyncio.sleep(restante)
        await lectura_de_corte("apertura del día")


async def descubrir_impresoras_vencidas():
    with closing(get_connection()) as connection:
        impresoras = connection.execute(
            """
            SELECT p.id
            FROM printers p

            LEFT JOIN (
                SELECT
                    printer_id,
                    MAX(
                        COALESCE(completed_at, started_at)
                    ) AS ultimo_descubrimiento
                FROM printer_discovery_runs
                GROUP BY printer_id
            ) d ON d.printer_id = p.id

            WHERE p.estado = 'ONLINE'

              AND (
                    d.ultimo_descubrimiento IS NULL
                    OR datetime(d.ultimo_descubrimiento)
                       <= datetime('now', ?)
              )

            ORDER BY
                d.ultimo_descubrimiento IS NOT NULL,
                d.ultimo_descubrimiento
            """,
            (f"-{INTERVALO_DESCUBRIMIENTO_HORAS} hours",),
        ).fetchall()

    if not impresoras:
        return

    print(
        f"[DESCUBRIMIENTO] {len(impresoras)} impresoras "
        "requieren actualización."
    )

    for impresora in impresoras:
        printer_id = impresora["id"]

        try:
            resultado = await descubrir_impresora(
                printer_id
            )

            print(
                f"[DESCUBRIMIENTO] Impresora {printer_id}: "
                f"{resultado.get('estado')}, "
                f"{resultado.get('objetos_guardados', 0)} objetos."
            )

        except asyncio.CancelledError:
            raise

        except Exception as error:
            print(
                f"[DESCUBRIMIENTO] Error en impresora "
                f"{printer_id}: {error}"
            )


async def ejecutar_monitoreo():
    print(
        "[MONITOREO] Servicio iniciado. "
        f"Comprobación: {INTERVALO_COMPROBACION} segundos. "
        f"Contadores: cada {INTERVALO_CONTADORES} segundos. "
        f"Descubrimiento: cada "
        f"{INTERVALO_DESCUBRIMIENTO_HORAS} horas."
    )

    siguiente_lectura_contadores = 0
    siguiente_lectura_produccion = 0
    siguiente_lectura_suministros = 0

    while True:
        try:
            await comprobar_impresoras()

            await descubrir_impresoras_vencidas()

            ahora = asyncio.get_running_loop().time()

            if ahora >= siguiente_lectura_contadores:
                await registrar_contadores_impresoras()
                await registrar_perfiles_impresoras()

                siguiente_lectura_contadores = (
                    asyncio.get_running_loop().time()
                    + INTERVALO_CONTADORES
                )

            if ahora >= siguiente_lectura_produccion:
                await registrar_produccion_impresoras()

                siguiente_lectura_produccion = (
                    asyncio.get_running_loop().time()
                    + INTERVALO_PRODUCCION
                )

            if ahora >= siguiente_lectura_suministros:
                await registrar_suministros_impresoras()

                siguiente_lectura_suministros = (
                    asyncio.get_running_loop().time()
                    + INTERVALO_SUMINISTROS
                )

        except asyncio.CancelledError:
            raise

        except Exception as error:
            print(
                f"[MONITOREO] Error en ciclo de monitoreo: {error}"
            )

        await asyncio.sleep(INTERVALO_COMPROBACION)
