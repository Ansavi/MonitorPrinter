import asyncio
import json
from pathlib import Path

from pysnmp.hlapi.v3arch.asyncio import (
    SnmpEngine,
    CommunityData,
    UdpTransportTarget,
    ContextData,
    ObjectType,
    ObjectIdentity,
    get_cmd,
)

from app.services.snmp_table_service import snmp_walk


BASE_DIR = Path(__file__).resolve().parent.parent.parent
CONFIG_FILE = BASE_DIR / "data" / "snmp_config.json"

SNMP_PORT = 161
SNMP_TIMEOUT = 3
SNMP_RETRIES = 1

SNMP_SCAN_TIMEOUT = 1.5
SNMP_SCAN_RETRIES = 0

# SYSTEM-MIB
OID_SYS_DESCR = "1.3.6.1.2.1.1.1.0"
OID_SYS_OBJECT_ID = "1.3.6.1.2.1.1.2.0"
OID_SYS_NAME = "1.3.6.1.2.1.1.5.0"

# HOST-RESOURCES-MIB
OID_HR_DEVICE_DESCR = "1.3.6.1.2.1.25.3.2.1.3"
OID_HR_DEVICE_ID = "1.3.6.1.2.1.25.3.2.1.4"

# ENTITY-MIB
OID_ENT_PHYSICAL_MFG_NAME = "1.3.6.1.2.1.47.1.1.1.1.12"
OID_ENT_PHYSICAL_MODEL_NAME = "1.3.6.1.2.1.47.1.1.1.1.13"
OID_ENT_PHYSICAL_SERIAL_NUM = "1.3.6.1.2.1.47.1.1.1.1.11"

# PRINTER-MIB
OID_PRT_GENERAL_PRINTER_NAME = "1.3.6.1.2.1.43.5.1.1.16"
OID_PRT_GENERAL_SERIAL_NUMBER = "1.3.6.1.2.1.43.5.1.1.17"

# IF-MIB
OID_MAC_BASE = "1.3.6.1.2.1.2.2.1.6"

# Printer-MIB: prtMarkerTable
OID_MARKER_COUNTER_UNIT = "1.3.6.1.2.1.43.10.2.1.3"
OID_MARKER_LIFE_COUNT = "1.3.6.1.2.1.43.10.2.1.4"

UNIDADES_CONTADOR = {
    1: "otra unidad",
    2: "unidad desconocida",
    3: "diezmil�?simas de pulgada",
    4: "micrómetros",
    5: "caracteres",
    6: "líneas",
    7: "impresiones",
    8: "hojas",
    9: "filas de puntos",
    11: "horas",
    12: "mil�?simas de onza",
    13: "d�?cimas de gramo",
    14: "cent�?simas de onza líquida",
    15: "d�?cimas de mililitro",
    16: "pies",
    17: "metros",
    18: "elementos",
    19: "porcentaje",
}


def cargar_configuracion():
    if not CONFIG_FILE.exists():
        raise FileNotFoundError(
            f"No se encontró el archivo de configuración: {CONFIG_FILE}"
        )

    with open(CONFIG_FILE, "r", encoding="utf-8") as archivo:
        configuracion = json.load(archivo)

    comunidad = configuracion.get("community", "")

    if not isinstance(comunidad, str) or not comunidad.strip():
        raise ValueError("La comunidad SNMP no está configurada.")

    return comunidad.strip()


def limpiar_valor(valor):
    """
    Normaliza valores SNMP y descarta respuestas que no representan
    información útil para la identificación.
    """

    if valor is None:
        return ""

    texto = str(valor).strip()

    if not texto:
        return ""

    texto_lower = texto.lower()

    valores_no_validos = {
        "unknown",
        "desconocido",
        "not available",
        "not specified",
        "n/a",
        "none",
        "null",
        "no such object",
        "no such instance",
        "no such name",
    }

    if texto_lower in valores_no_validos:
        return ""

    if texto_lower.startswith("nosuch"):
        return ""

    return texto


def obtener_datos_walk(resultado, oid_base):
    """
    Convierte un WALK en un diccionario:
    índice completo -> valor.

    No presupone que el índice sea 1.
    """

    datos = {}

    if not isinstance(resultado, dict):
        return datos

    if not resultado.get("exito"):
        return datos

    base = oid_base.strip(".")
    prefijo = base + "."

    for elemento in resultado.get("datos", []):
        oid = str(elemento.get("oid", "")).strip(".")

        if not oid.startswith(prefijo):
            continue

        indice = oid[len(prefijo):]

        if not indice:
            continue

        valor = limpiar_valor(elemento.get("valor"))

        if valor:
            datos[indice] = valor

    return datos


def primer_valor_util(*valores):
    for valor in valores:
        texto = limpiar_valor(valor)

        if texto:
            return texto

    return ""


def seleccionar_valor_tabla(*tablas):
    """
    Selecciona el primer valor útil encontrado en las tablas
    proporcionadas, respetando el orden de prioridad.
    """

    for tabla in tablas:
        if not isinstance(tabla, dict):
            continue

        for indice in sorted(
            tabla,
            key=lambda elemento: tuple(
                (0, int(parte)) if parte.isdigit() else (1, parte)
                for parte in elemento.split(".")
            ),
        ):
            valor = limpiar_valor(tabla[indice])

            if valor:
                return valor, indice

    return "", None


def inferir_fabricante_desde_descripciones(descripcion, *referencias):
    """Obtiene el nombre del fabricante desde SYSTEM-MIB sysDescr.

    No utiliza el modelo ni listas cerradas de fabricantes. Elimina
    únicamente un sufijo genérico de descripción del tipo de dispositivo.
    """
    descripcion = limpiar_valor(descripcion)
    if not descripcion:
        return ""

    sufijos_genericos = (
        " printing system",
    )

    descripcion_normalizada = descripcion.casefold()
    for sufijo in sufijos_genericos:
        if descripcion_normalizada.endswith(sufijo):
            descripcion = descripcion[:-len(sufijo)].strip()
            break

    return limpiar_valor(descripcion)


async def snmp_get(ip, oid, timeout=None, retries=None):
    engine = SnmpEngine()

    try:
        comunidad = cargar_configuracion()

        transporte = await UdpTransportTarget.create(
            (ip, SNMP_PORT),
            timeout=SNMP_TIMEOUT if timeout is None else timeout,
            retries=SNMP_RETRIES if retries is None else retries,
        )

        resultado = await get_cmd(
            engine,
            CommunityData(comunidad, mpModel=1),
            transporte,
            ContextData(),
            ObjectType(ObjectIdentity(oid)),
        )

        error_indication, error_status, error_index, var_binds = resultado

        if error_indication:
            return {
                "exito": False,
                "ip": ip,
                "error": str(error_indication),
            }

        if error_status:
            return {
                "exito": False,
                "ip": ip,
                "error": (
                    f"{error_status.prettyPrint()} "
                    f"en la posición {error_index}"
                ),
            }

        datos = {
            str(nombre): str(valor)
            for nombre, valor in var_binds
        }

        return {
            "exito": bool(datos),
            "ip": ip,
            "datos": datos,
            "error": None if datos else "El dispositivo no devolvió datos.",
        }

    except Exception as error:
        return {
            "exito": False,
            "ip": ip,
            "error": str(error),
        }

    finally:
        engine.close_dispatcher()


async def consultar_mac(ip, timeout=None, retries=None):
    """
    Conserva el mecanismo de consulta MAC.
    Consulta las primeras 10 interfaces SNMP.
    """

    comunidad = cargar_configuracion()
    engine = SnmpEngine()

    tiempo_espera = (
        SNMP_TIMEOUT if timeout is None else timeout
    )
    reintentos = (
        SNMP_RETRIES if retries is None else retries
    )

    try:
        transport = await UdpTransportTarget.create(
            (ip, SNMP_PORT),
            timeout=tiempo_espera,
            retries=reintentos,
        )

        async def consultar_interfaz(indice):
            oid = f"{OID_MAC_BASE}.{indice}"

            try:
                resultado = await get_cmd(
                    engine,
                    CommunityData(comunidad, mpModel=1),
                    transport,
                    ContextData(),
                    ObjectType(ObjectIdentity(oid)),
                )

                (
                    error_indication,
                    error_status,
                    error_index,
                    var_binds,
                ) = resultado

                if error_indication or error_status or not var_binds:
                    return None

                valor = var_binds[0][1]

                if not hasattr(valor, "asOctets"):
                    return None

                bytes_mac = valor.asOctets()

                if len(bytes_mac) != 6 or not any(bytes_mac):
                    return None

                mac = ":".join(
                    f"{byte:02X}" for byte in bytes_mac
                )

                return {
                    "exito": True,
                    "ip": ip,
                    "mac": mac,
                    "interfaz": indice,
                }

            except Exception:
                return None

        resultados = await asyncio.gather(
            *[
                consultar_interfaz(indice)
                for indice in range(1, 11)
            ],
            return_exceptions=True,
        )

        for resultado in resultados:
            if isinstance(resultado, dict) and resultado.get("exito"):
                return resultado

        return {
            "exito": False,
            "ip": ip,
            "error": (
                "No se encontró una dirección MAC válida "
                "en las primeras 10 interfaces."
            ),
        }

    except Exception as error:
        return {
            "exito": False,
            "ip": ip,
            "error": str(error),
        }

    finally:
        engine.close_dispatcher()


async def consultar_modelo(ip, timeout=None, retries=None):
    """
    Busca el modelo mediante distintas fuentes MIB.

    Prioridad:
    1. ENTITY-MIB entPhysicalModelName.
    2. HOST-RESOURCES-MIB hrDeviceDescr.
    3. HOST-RESOURCES-MIB hrDeviceID.
    4. SYSTEM-MIB sysDescr como último recurso.

    prtGeneralPrinterName no se considera modelo comercial.
    """

    parametros = {
        "timeout": SNMP_TIMEOUT if timeout is None else timeout,
        "retries": SNMP_RETRIES if retries is None else retries,
    }

    resultados = await asyncio.gather(
        snmp_walk(ip, OID_ENT_PHYSICAL_MODEL_NAME),
        snmp_walk(ip, OID_HR_DEVICE_DESCR),
        snmp_walk(ip, OID_HR_DEVICE_ID),
        snmp_get(ip, OID_SYS_DESCR, **parametros),
        return_exceptions=True,
    )

    resultado_entity, resultado_descr, resultado_id, resultado_sys = resultados

    tabla_entity = (
        obtener_datos_walk(resultado_entity, OID_ENT_PHYSICAL_MODEL_NAME)
        if isinstance(resultado_entity, dict)
        else {}
    )

    tabla_descr = (
        obtener_datos_walk(resultado_descr, OID_HR_DEVICE_DESCR)
        if isinstance(resultado_descr, dict)
        else {}
    )

    tabla_id = (
        obtener_datos_walk(resultado_id, OID_HR_DEVICE_ID)
        if isinstance(resultado_id, dict)
        else {}
    )

    modelo, indice = seleccionar_valor_tabla(
        tabla_entity,
        tabla_descr,
        tabla_id,
    )

    fuente = ""

    if modelo:
        if indice in tabla_entity:
            fuente = "ENTITY-MIB"
        elif indice in tabla_descr:
            fuente = "HOST-RESOURCES-MIB hrDeviceDescr"
        else:
            fuente = "HOST-RESOURCES-MIB hrDeviceID"

    if not modelo and isinstance(resultado_sys, dict):
        if resultado_sys.get("exito"):
            modelo = limpiar_valor(
                next(iter(resultado_sys.get("datos", {}).values()), "")
            )
            if modelo:
                fuente = "SYSTEM-MIB sysDescr"

    return {
        "exito": bool(modelo),
        "ip": ip,
        "modelo": modelo,
        "fuente": fuente,
        "error": None if modelo else "No se encontró un modelo en las MIB consultadas.",
    }


async def consultar_identificacion(ip, timeout=None, retries=None):
    """
    Identificación multimarca mediante MIB estándar.

    Fabricante:
        1. ENTITY-MIB entPhysicalMfgName.
        2. Inferencia contextual mediante SYSTEM-MIB sysDescr
           y otras descripciones MIB disponibles.

    Modelo:
        ENTITY-MIB, HOST-RESOURCES-MIB y SYSTEM-MIB.

    Serie:
        ENTITY-MIB y PRINTER-MIB.

    Nombre:
        SYSTEM-MIB y PRINTER-MIB.

    No utiliza listas cerradas de fabricantes ni modelos.
    """

    parametros = {
        "timeout": SNMP_TIMEOUT if timeout is None else timeout,
        "retries": SNMP_RETRIES if retries is None else retries,
    }

    consultas = await asyncio.gather(
        snmp_get(ip, OID_SYS_NAME, **parametros),
        snmp_get(ip, OID_SYS_DESCR, **parametros),
        snmp_get(ip, OID_SYS_OBJECT_ID, **parametros),

        snmp_walk(ip, OID_ENT_PHYSICAL_MFG_NAME),
        snmp_walk(ip, OID_ENT_PHYSICAL_MODEL_NAME),
        snmp_walk(ip, OID_ENT_PHYSICAL_SERIAL_NUM),

        snmp_walk(ip, OID_HR_DEVICE_DESCR),
        snmp_walk(ip, OID_HR_DEVICE_ID),

        snmp_walk(ip, OID_PRT_GENERAL_PRINTER_NAME),
        snmp_walk(ip, OID_PRT_GENERAL_SERIAL_NUMBER),

        consultar_mac(
            ip,
            timeout=parametros["timeout"],
            retries=parametros["retries"],
        ),

        return_exceptions=True,
    )

    (
        resultado_nombre,
        resultado_descripcion,
        resultado_object_id,
        resultado_fabricante,
        resultado_modelo,
        resultado_serie_entity,
        resultado_hr_descr,
        resultado_hr_id,
        resultado_nombre_impresora,
        resultado_serie_printer,
        resultado_mac,
    ) = consultas

    def valor_get(resultado):
        if not isinstance(resultado, dict):
            return ""

        if not resultado.get("exito"):
            return ""

        return limpiar_valor(
            next(iter(resultado.get("datos", {}).values()), "")
        )

    def tabla(resultado, oid):
        if not isinstance(resultado, dict):
            return {}

        return obtener_datos_walk(resultado, oid)

    # Tablas SNMP.
    tabla_fabricante = tabla(
        resultado_fabricante,
        OID_ENT_PHYSICAL_MFG_NAME,
    )

    tabla_modelo = tabla(
        resultado_modelo,
        OID_ENT_PHYSICAL_MODEL_NAME,
    )

    tabla_hr_descr = tabla(
        resultado_hr_descr,
        OID_HR_DEVICE_DESCR,
    )

    tabla_hr_id = tabla(
        resultado_hr_id,
        OID_HR_DEVICE_ID,
    )

    # Modelo comercial.
    modelo, indice_modelo = seleccionar_valor_tabla(
        tabla_modelo,
        tabla_hr_descr,
        tabla_hr_id,
    )

    fuente_modelo = ""

    if modelo:
        if indice_modelo in tabla_modelo:
            fuente_modelo = "ENTITY-MIB entPhysicalModelName"
        elif indice_modelo in tabla_hr_descr:
            fuente_modelo = "HOST-RESOURCES-MIB hrDeviceDescr"
        else:
            fuente_modelo = "HOST-RESOURCES-MIB hrDeviceID"

    descripcion = valor_get(resultado_descripcion)

    if not modelo and descripcion:
        modelo = descripcion
        fuente_modelo = "SYSTEM-MIB sysDescr (descripción alternativa)"

    # Fabricante: primero ENTITY-MIB, asociado al mismo índice del modelo.
    fabricante = ""
    indice_fabricante = None
    fuente_fabricante = ""

    if (
        fuente_modelo == "ENTITY-MIB entPhysicalModelName"
        and indice_modelo is not None
    ):
        fabricante = limpiar_valor(
            tabla_fabricante.get(indice_modelo)
        )

        if fabricante:
            indice_fabricante = indice_modelo
            fuente_fabricante = (
                "ENTITY-MIB entPhysicalMfgName "
                "(misma entidad física que el modelo)"
            )

    # Fallback: nombre completo del fabricante proporcionado por sysDescr.
    # No se infiere la marca a partir del identificador del modelo.
    if not fabricante and descripcion:
        fabricante = inferir_fabricante_desde_descripciones(descripcion)

        if fabricante:
            fuente_fabricante = (
                "SYSTEM-MIB sysDescr "
                "(nombre completo, sufijo descriptivo genérico eliminado)"
            )

    # Normalizar todos los fabricantes: primera palabra, formato titulo.
    if fabricante:
        fabricante = limpiar_valor(fabricante).split()[0].capitalize()

    # Número de serie.
    tabla_serie_entity = tabla(
        resultado_serie_entity,
        OID_ENT_PHYSICAL_SERIAL_NUM,
    )

    tabla_serie_printer = tabla(
        resultado_serie_printer,
        OID_PRT_GENERAL_SERIAL_NUMBER,
    )

    numero_serie, indice_serie = seleccionar_valor_tabla(
        tabla_serie_entity,
        tabla_serie_printer,
    )

    fuente_serie = ""

    if numero_serie:
        if indice_serie in tabla_serie_entity:
            fuente_serie = "ENTITY-MIB entPhysicalSerialNum"
        else:
            fuente_serie = "PRINTER-MIB prtGeneralSerialNumber"

    # Nombre del dispositivo.
    nombre = valor_get(resultado_nombre)

    tabla_nombre_impresora = tabla(
        resultado_nombre_impresora,
        OID_PRT_GENERAL_PRINTER_NAME,
    )

    nombre_impresora, _ = seleccionar_valor_tabla(
        tabla_nombre_impresora,
    )

    # Identificador del objeto del sistema.
    object_id = valor_get(resultado_object_id)

    # MAC.
    mac = ""

    if isinstance(resultado_mac, dict):
        mac = resultado_mac.get("mac", "")

    # Errores y evidencias.
    errores = {}

    if not fabricante:
        errores["fabricante"] = (
            "No se encontró fabricante en ENTITY-MIB ni se pudo "
            "inferir mediante las descripciones SNMP disponibles. "
            "Se conserva sysObjectID como evidencia complementaria."
        )

    if not modelo:
        errores["modelo"] = (
            "No se encontró descripción o identificador de modelo."
        )

    if not numero_serie:
        errores["numero_serie"] = (
            "No se encontró número de serie en las tablas consultadas."
        )

    if not mac:
        if isinstance(resultado_mac, dict):
            errores["mac"] = resultado_mac.get(
                "error",
                "MAC no disponible",
            )
        else:
            errores["mac"] = (
                "No se pudo completar la consulta MAC."
            )

    fuentes_consultadas = {
        "fabricante": (
            "ENTITY-MIB entPhysicalMfgName / "
            "SYSTEM-MIB sysDescr / HOST-RESOURCES-MIB"
        ),
        "modelo": (
            "ENTITY-MIB / HOST-RESOURCES-MIB / SYSTEM-MIB"
        ),
        "numero_serie": "ENTITY-MIB / PRINTER-MIB",
        "mac": "IF-MIB ifPhysAddress",
        "object_id": "SYSTEM-MIB sysObjectID",
    }

    return {
        "exito": bool(
            fabricante
            or modelo
            or numero_serie
            or mac
            or nombre
        ),
        "ip": ip,
        "fabricante": fabricante,
        "modelo": modelo,
        "nombre": nombre,
        "nombre_impresora": nombre_impresora,
        "numero_serie": numero_serie,
        "mac": mac,
        "descripcion": descripcion,
        "object_id": object_id,
        "fuentes": {
            "fabricante": fuente_fabricante,
            "modelo": fuente_modelo,
            "numero_serie": fuente_serie,
            "mac": "IF-MIB ifPhysAddress" if mac else "",
        },
        "indices_tabla": {
            "fabricante": indice_fabricante,
            "modelo": indice_modelo,
            "numero_serie": indice_serie,
        },
        "fuentes_consultadas": fuentes_consultadas,
        "errores": errores,
    }


async def consultar_descripcion(ip):
    resultado = await snmp_get(ip, OID_SYS_DESCR)

    if not resultado.get("exito"):
        return resultado

    descripcion = next(
        iter(resultado.get("datos", {}).values()),
        "",
    )

    return {
        "exito": True,
        "ip": ip,
        "descripcion": descripcion,
        "mensaje": "Consulta SNMP realizada correctamente.",
    }


async def consultar_valor(ip, oid):
    resultado = await snmp_get(ip, oid)

    if not resultado.get("exito"):
        return None

    valor = next(
        iter(resultado.get("datos", {}).values()),
        None,
    )

    try:
        return int(valor)
    except (TypeError, ValueError):
        return None


def extraer_indices_contadores(datos, oid_base):
    """
    Obtiene el sufijo completo de cada OID.
    No presupone una cantidad fija de índices.
    """

    resultado = {}
    base = oid_base.strip(".")

    for elemento in datos:
        oid = str(elemento.get("oid", "")).strip(".")

        if not oid.startswith(base + "."):
            continue

        indice = oid[len(base) + 1:]

        if not indice:
            continue

        try:
            valor = int(str(elemento.get("valor")).strip())
        except (TypeError, ValueError):
            continue

        if valor < 0:
            continue

        resultado[indice] = valor

    return resultado


def ordenar_indices(indice):
    try:
        return tuple(int(parte) for parte in indice.split("."))
    except ValueError:
        return ()


async def consultar_contadores_generico(ip, marca="", modelo=""):
    """
    Consulta contadores mediante Printer-MIB,
    sin OID particulares de fabricantes.
    """

    resultado_contadores, resultado_unidades = await asyncio.gather(
        snmp_walk(ip, OID_MARKER_LIFE_COUNT),
        snmp_walk(ip, OID_MARKER_COUNTER_UNIT),
    )

    errores = []

    if not resultado_contadores.get("exito"):
        errores.append({
            "tabla": "prtMarkerLifeCount",
            "error": resultado_contadores.get("error"),
        })

    if not resultado_unidades.get("exito"):
        errores.append({
            "tabla": "prtMarkerCounterUnit",
            "error": resultado_unidades.get("error"),
        })

    contadores = extraer_indices_contadores(
        resultado_contadores.get("datos", []),
        OID_MARKER_LIFE_COUNT,
    )

    unidades = extraer_indices_contadores(
        resultado_unidades.get("datos", []),
        OID_MARKER_COUNTER_UNIT,
    )

    detalles = []

    for indice, contador in contadores.items():
        unidad_codigo = unidades.get(indice)

        unidad = (
            UNIDADES_CONTADOR.get(
                unidad_codigo,
                f"unidad SNMP {unidad_codigo}",
            )
            if unidad_codigo is not None
            else "unidad no identificada"
        )

        detalles.append({
            "indice": indice,
            "contador": contador,
            "unidad_codigo": unidad_codigo,
            "unidad": unidad,
            "origen": "Printer-MIB",
            "oid_contador": f"{OID_MARKER_LIFE_COUNT}.{indice}",
            "oid_unidad": (
                f"{OID_MARKER_COUNTER_UNIT}.{indice}"
                if unidad_codigo is not None
                else None
            ),
        })

    detalles.sort(key=lambda item: ordenar_indices(item["indice"]))

    if not detalles:
        return {
            "exito": False,
            "ip": ip,
            "marca": marca,
            "modelo": modelo,
            "contador_general": None,
            "unidad_contador_general": None,
            "cantidad_contadores_detectados": 0,
            "detalle_contadores": [],
            "errores": errores,
            "error": "No se encontraron contadores válidos en Printer-MIB.",
            "metodo": "Printer-MIB dinámico",
        }

    contador_general = None
    unidad_general = None
    indice_principal = None

    if len(detalles) == 1:
        principal = detalles[0]
        contador_general = principal["contador"]
        unidad_general = principal["unidad"]
        indice_principal = principal["indice"]

    return {
        "exito": True,
        "ip": ip,
        "marca": marca,
        "modelo": modelo,
        "contador_general": contador_general,
        "unidad_contador_general": unidad_general,
        "indice_contador": indice_principal,
        "cantidad_contadores_detectados": len(detalles),
        "detalle_contadores": detalles,
        "errores": errores,
        "metodo": "Printer-MIB dinámico",
        "observacion": (
            "Contador general identificado."
            if len(detalles) == 1
            else
            "Se detectaron varios marcadores. "
            "Se conservan sus contadores por separado."
        ),
    }


async def consultar_contadores(ip, marca="", modelo=""):
    return await consultar_contadores_generico(
        ip,
        marca,
        modelo,
    )