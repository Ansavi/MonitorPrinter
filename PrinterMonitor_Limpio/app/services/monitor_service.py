import asyncio
import math
from datetime import datetime, timedelta
from contextlib import closing

from app.database import get_connection
from app.services.snmp_service import (
    snmp_get,
    OID_SYS_DESCR,
    consultar_contadores,
)
from app.services.discovery_service import descubrir_impresora


INTERVALO_COMPROBACION = 60
INTERVALO_DESCUBRIMIENTO_HORAS = 6
INTERVALO_CONTADORES = 300  # 5 minutos

MAX_CONCURRENTES = 20
SNMP_TIMEOUT_MONITOR = 3
SNMP_RETRIES_MONITOR = 1

# Mantenimiento: los historiales crecen sin límite (una fila por contador
# cada 5 minutos). Se conservan 90 días y se purga una vez al día.
RETENCION_HISTORIAL_DIAS = 90
INTERVALO_LIMPIEZA_SEGUNDOS = 24 * 60 * 60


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


def limpiar_historiales_antiguos(dias=RETENCION_HISTORIAL_DIAS):
    """
    Elimina registros históricos más antiguos que `dias`.

    Se compara únicamente substr(fecha, 1, 10) para que funcione con
    ambos formatos de timestamp usados en el proyecto
    ("YYYY-MM-DD HH:MM:SS" e ISO "YYYY-MM-DDTHH:MM:SS...").
    """
    limite = (
        datetime.now().date() - timedelta(days=dias)
    ).isoformat()

    with closing(get_connection()) as connection:
        # Primero las ejecuciones: sus objetos se eliminan en cascada.
        runs = connection.execute(
            """
            DELETE FROM printer_discovery_runs
            WHERE substr(started_at, 1, 10) < ?
            """,
            (limite,),
        ).rowcount

        metrics = connection.execute(
            """
            DELETE FROM printer_metrics_history
            WHERE substr(recorded_at, 1, 10) < ?
            """,
            (limite,),
        ).rowcount

        supplies = connection.execute(
            """
            DELETE FROM printer_supplies_history
            WHERE substr(recorded_at, 1, 10) < ?
            """,
            (limite,),
        ).rowcount

        objects = connection.execute(
            """
            DELETE FROM printer_discovery_objects
            WHERE substr(observed_at, 1, 10) < ?
            """,
            (limite,),
        ).rowcount

        connection.commit()

    total = runs + metrics + supplies + objects

    print(
        f"[MANTENIMIENTO] Purga de historiales ({dias} días): "
        f"{metrics} métricas, {supplies} consumibles, "
        f"{runs} ejecuciones, {objects} objetos eliminados. "
        f"Total: {total}"
    )

    return total


async def ejecutar_monitoreo():
    print(
        "[MONITOREO] Servicio iniciado. "
        f"Comprobación: {INTERVALO_COMPROBACION} segundos. "
        f"Contadores: cada {INTERVALO_CONTADORES} segundos. "
        f"Descubrimiento: cada "
        f"{INTERVALO_DESCUBRIMIENTO_HORAS} horas."
    )

    siguiente_lectura_contadores = 0
    siguiente_limpieza = 0

    while True:
        try:
            await comprobar_impresoras()

            await descubrir_impresoras_vencidas()

            ahora = asyncio.get_running_loop().time()

            if ahora >= siguiente_lectura_contadores:
                await registrar_contadores_impresoras()

                siguiente_lectura_contadores = (
                    asyncio.get_running_loop().time()
                    + INTERVALO_CONTADORES
                )

            if ahora >= siguiente_limpieza:
                try:
                    await asyncio.to_thread(
                        limpiar_historiales_antiguos
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    print(
                        f"[MANTENIMIENTO] Error en limpieza: "
                        f"{error}"
                    )

                siguiente_limpieza = (
                    asyncio.get_running_loop().time()
                    + INTERVALO_LIMPIEZA_SEGUNDOS
                )

        except asyncio.CancelledError:
            raise

        except Exception as error:
            print(
                f"[MONITOREO] Error en ciclo de monitoreo: {error}"
            )

        await asyncio.sleep(INTERVALO_COMPROBACION)
