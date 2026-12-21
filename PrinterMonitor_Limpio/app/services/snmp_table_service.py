
import json
from pathlib import Path

from pysnmp.hlapi.v3arch.asyncio import (
    SnmpEngine,
    CommunityData,
    UdpTransportTarget,
    ContextData,
    ObjectType,
    ObjectIdentity,
    bulk_walk_cmd,
)


BASE_DIR = Path(__file__).resolve().parent.parent.parent
CONFIG_FILE = BASE_DIR / "data" / "snmp_config.json"

SNMP_PORT = 161
SNMP_TIMEOUT = 3
SNMP_RETRIES = 1

MAX_REPETITIONS = 25
MAX_VARBINDS = 1000


def cargar_comunidad():
    if not CONFIG_FILE.exists():
        raise FileNotFoundError(
            f"No se encontró la configuración SNMP: {CONFIG_FILE}"
        )

    with open(CONFIG_FILE, "r", encoding="utf-8") as archivo:
        configuracion = json.load(archivo)

    comunidad = configuracion.get("community", "").strip()

    if not comunidad:
        raise ValueError("La comunidad SNMP no está configurada.")

    return comunidad


async def snmp_walk(ip, oid_base):
    """
    Recorre dinámicamente una tabla SNMP mediante BULK WALK.

    Devuelve los OID y valores encontrados dentro del subárbol indicado.
    No modifica la base de datos ni el estado de la impresora.
    """

    engine = SnmpEngine()

    try:
        comunidad = cargar_comunidad()

        transporte = await UdpTransportTarget.create(
            (ip, SNMP_PORT),
            timeout=SNMP_TIMEOUT,
            retries=SNMP_RETRIES,
        )

        prefijo = oid_base.rstrip(".") + "."
        datos = []

        generador = bulk_walk_cmd(
            engine,
            CommunityData(comunidad, mpModel=1),
            transporte,
            ContextData(),
            0,
            MAX_REPETITIONS,
            ObjectType(ObjectIdentity(oid_base)),
            lexicographicMode=False,
        )

        async for error_indication, error_status, error_index, var_binds in generador:

            if error_indication:
                return {
                    "exito": False,
                    "ip": ip,
                    "oid_base": oid_base,
                    "datos": [],
                    "error": str(error_indication),
                }

            if error_status:
                return {
                    "exito": False,
                    "ip": ip,
                    "oid_base": oid_base,
                    "datos": [],
                    "error": error_status.prettyPrint(),
                }

            if not var_binds:
                break

            for nombre, valor in var_binds:
                oid_actual = str(nombre)

                if not oid_actual.startswith(prefijo):
                    return {
                        "exito": True,
                        "ip": ip,
                        "oid_base": oid_base,
                        "cantidad": len(datos),
                        "datos": datos,
                        "error": None,
                    }

                datos.append({
                    "oid": oid_actual,
                    "valor": str(valor),
                })

                if len(datos) >= MAX_VARBINDS:
                    return {
                        "exito": False,
                        "ip": ip,
                        "oid_base": oid_base,
                        "cantidad": len(datos),
                        "datos": datos,
                        "error": "Se alcanzó el límite de seguridad de respuestas SNMP.",
                    }

        return {
            "exito": True,
            "ip": ip,
            "oid_base": oid_base,
            "cantidad": len(datos),
            "datos": datos,
            "error": None,
        }

    except Exception as error:
        return {
            "exito": False,
            "ip": ip,
            "oid_base": oid_base,
            "datos": [],
            "error": str(error),
        }

    finally:
        engine.close_dispatcher()
