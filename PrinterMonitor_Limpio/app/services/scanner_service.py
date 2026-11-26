
import asyncio
import ipaddress

from app.database import get_connection
from app.services.snmp_service import (
    SNMP_SCAN_TIMEOUT,
    SNMP_SCAN_RETRIES,
    consultar_identificacion,
)
from app.services.snmp_table_service import snmp_walk


MAX_CONCURRENCIA = 20
MAX_IPS_POR_ESCANEO = 4096

# Printer-MIB: rama general de impresoras.
OID_PRINTER_MIB = "1.3.6.1.2.1.43"

# HOST-RESOURCES-MIB: tipo de dispositivo.
OID_HR_DEVICE_TYPE = "1.3.6.1.2.1.25.3.2.1.2"

# HOST-RESOURCES-MIB: valor estándar hrDevicePrinter.
OID_HR_DEVICE_PRINTER = "1.3.6.1.2.1.25.3.1.5"


def obtener_ips_registradas():
    """
    Obtiene las IP de las impresoras existentes.
    No modifica la base de datos.
    """
    try:
        with get_connection() as connection:
            filas = connection.execute(
                "SELECT ip FROM printers"
            ).fetchall()

        return {
            str(fila["ip"]).strip()
            for fila in filas
            if fila["ip"]
        }

    except Exception:
        return set()


async def consultar_evidencia_impresora(ip):
    """
    Comprueba dos evidencias SNMP independientes:

    1. Presencia de objetos en Printer-MIB.
    2. Identificación explícita hrDevicePrinter
       en HOST-RESOURCES-MIB.

    Basta una evidencia positiva para clasificar
    el dispositivo como impresora.
    """

    try:
        respuesta_printer, respuesta_hr = await asyncio.gather(
            snmp_walk(ip, OID_PRINTER_MIB),
            snmp_walk(ip, OID_HR_DEVICE_TYPE),
            return_exceptions=True,
        )

        evidencia_printer = False
        evidencia_hr = False

        if isinstance(respuesta_printer, dict):
            if respuesta_printer.get("exito"):
                evidencia_printer = bool(
                    respuesta_printer.get("datos", [])
                )

        if isinstance(respuesta_hr, dict):
            if respuesta_hr.get("exito"):
                evidencia_hr = any(
                    str(elemento.get("valor", "")).strip()
                    == OID_HR_DEVICE_PRINTER
                    for elemento in respuesta_hr.get("datos", [])
                    if isinstance(elemento, dict)
                )

        evidencias = []

        if evidencia_printer:
            evidencias.append("PRINTER-MIB")

        if evidencia_hr:
            evidencias.append("HOST-RESOURCES-MIB")

        return {
            "es_impresora": bool(evidencias),
            "evidencias": evidencias,
        }

    except Exception:
        return {
            "es_impresora": False,
            "evidencias": [],
        }


async def consultar_dispositivo(ip, semaforo, ips_registradas):
    """
    Comprueba si una IP corresponde a una impresora.

    Solo realiza identificación detallada cuando encuentra
    evidencia de impresora o cuando ya está registrada.
    """

    registrado = ip in ips_registradas

    resultado_base = {
        "ip": ip,
        "fabricante": "",
        "marca": "",
        "modelo": "",
        "nombre": "",
        "nombre_impresora": "",
        "numero_serie": "",
        "mac": "",
        "descripcion": "",
        "object_id": "",
        "fuentes": {},
        "errores": {},
        "snmp": False,
        "detectado": False,
        "es_impresora": registrado,
        "ya_registrada": registrado,
    }

    async with semaforo:
        try:
            evidencia = await consultar_evidencia_impresora(ip)

            if not isinstance(evidencia, dict):
                evidencia = {
                    "es_impresora": False,
                    "evidencias": [],
                }

            es_impresora = (
                registrado
                or evidencia.get("es_impresora", False)
            )

            # Los dispositivos sin evidencia de impresora
            # no se incorporan a los resultados.
            if not es_impresora:
                return {
                    **resultado_base,
                    "snmp": bool(evidencia.get("evidencias")),
                    "detectado": False,
                    "es_impresora": False,
                    "evidencia_impresora": None,
                }

            identificacion = await consultar_identificacion(
                ip,
                timeout=SNMP_SCAN_TIMEOUT,
                retries=SNMP_SCAN_RETRIES,
            )

            if not isinstance(identificacion, dict):
                identificacion = {}

            fabricante = identificacion.get("fabricante", "")

            return {
                "ip": ip,
                "fabricante": fabricante,
                "marca": fabricante,
                "modelo": identificacion.get("modelo", ""),
                "nombre": identificacion.get("nombre", ""),
                "nombre_impresora": identificacion.get(
                    "nombre_impresora", ""
                ),
                "numero_serie": identificacion.get(
                    "numero_serie", ""
                ),
                "mac": identificacion.get("mac", ""),
                "descripcion": identificacion.get(
                    "descripcion", ""
                ),
                "object_id": identificacion.get("object_id", ""),
                "fuentes": identificacion.get("fuentes", {}),
                "errores": identificacion.get("errores", {}),
                "snmp": True,
                "detectado": True,
                "es_impresora": True,
                "ya_registrada": registrado,
                "evidencia_impresora": (
                    "INVENTARIO"
                    if registrado
                    else evidencia.get("evidencias", [])
                ),
            }

        except Exception as error:
            if registrado:
                resultado_base["errores"] = {
                    "escaneo": str(error)
                }
                return resultado_base

            return None


async def escanear_rango(ip_inicial, ip_final):
    """
    Busca exclusivamente impresoras dentro de un rango IPv4.

    Los dispositivos SNMP que no sean impresoras y las IP
    sin respuesta no se incluyen en la lista de resultados.

    No registra ni modifica impresoras en la base de datos.
    """

    try:
        inicio = ipaddress.ip_address(ip_inicial)
        fin = ipaddress.ip_address(ip_final)

        if inicio.version != 4 or fin.version != 4:
            return {
                "exito": False,
                "error": "Solo se permiten direcciones IPv4.",
            }

        if int(inicio) > int(fin):
            return {
                "exito": False,
                "error": (
                    "La IP inicial no puede ser mayor "
                    "que la IP final."
                ),
            }

        total_ips = int(fin) - int(inicio) + 1

        if total_ips > MAX_IPS_POR_ESCANEO:
            return {
                "exito": False,
                "error": (
                    f"El rango contiene {total_ips} direcciones IP. "
                    f"El máximo permitido es "
                    f"{MAX_IPS_POR_ESCANEO}."
                ),
            }

        ips_registradas = obtener_ips_registradas()
        semaforo = asyncio.Semaphore(MAX_CONCURRENCIA)

        tareas = [
            consultar_dispositivo(
                str(ipaddress.IPv4Address(numero)),
                semaforo,
                ips_registradas,
            )
            for numero in range(
                int(inicio),
                int(fin) + 1,
            )
        ]

        resultados = await asyncio.gather(
            *tareas,
            return_exceptions=True,
        )

        impresoras = [
            resultado
            for resultado in resultados
            if isinstance(resultado, dict)
            and resultado.get("es_impresora")
            and resultado.get("detectado")
        ]

        impresoras_registradas_sin_respuesta = [
            resultado
            for resultado in resultados
            if isinstance(resultado, dict)
            and resultado.get("ya_registrada")
            and resultado.get("es_impresora")
            and not resultado.get("detectado")
        ]

        impresoras.extend(
            impresoras_registradas_sin_respuesta
        )

        impresoras_detectadas = sum(
            1
            for item in impresoras
            if item.get("detectado")
        )

        otros_dispositivos_snmp = sum(
            1
            for resultado in resultados
            if isinstance(resultado, dict)
            and resultado.get("snmp")
            and not resultado.get("es_impresora")
        )

        sin_respuesta = max(
            0,
            total_ips
            - impresoras_detectadas
            - otros_dispositivos_snmp
        )

        return {
            "exito": True,
            "ip_inicial": str(inicio),
            "ip_final": str(fin),
            "total_ips": total_ips,
            "total_consultadas": total_ips,
            "total_encontrados": impresoras_detectadas,
            "impresoras_detectadas": impresoras_detectadas,
            "otros_dispositivos_snmp": otros_dispositivos_snmp,
            "sin_respuesta": sin_respuesta,
            "resultados": impresoras,
            "dispositivos": impresoras,
            "mensaje": "Escaneo de impresoras finalizado correctamente.",
        }

    except ValueError:
        return {
            "exito": False,
            "error": (
                "El rango contiene una dirección IP no válida."
            ),
        }

    except Exception as error:
        return {
            "exito": False,
            "error": f"Error durante el escaneo: {str(error)}",
        }
