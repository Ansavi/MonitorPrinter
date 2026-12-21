"""
Plausibilidad de contadores acumulados.

Un contador de paginas solo sube. Si un equipo responde 0 cuando antes ya
habia superado 0 (por ejemplo al despertar de la suspension, o con un SNMP
limitado), esa lectura es invalida: no se guarda ni se muestra. Un reinicio
real del contador (vuelve a un valor positivo menor) si se acepta.
"""
import time

PREFIJOS_ACUMULADOS = ("marker_life_count", "produccion_", "contador_general")
_ultimo_aviso = {}  # (printer_id, clave) -> momento del ultimo aviso en el log


def es_clave_acumulada(clave):
    return str(clave).startswith(PREFIJOS_ACUMULADOS)


def hay_lectura_positiva_previa(connection, printer_id, clave, oid=None):
    consulta = (
        "SELECT 1 FROM printer_metrics_history "
        "WHERE printer_id = ? AND metric_key = ? AND value_numeric > 0"
    )
    parametros = [printer_id, clave]
    if oid and str(clave).startswith("produccion_"):
        consulta += " AND source_oid = ?"
        parametros.append(oid)
    consulta += " LIMIT 1"
    return connection.execute(consulta, parametros).fetchone() is not None


def avisar_descarte(printer_id, clave):
    # Un aviso por equipo y contador cada hora, para no llenar el log.
    ahora = time.monotonic()
    llave = (printer_id, clave)
    if ahora - _ultimo_aviso.get(llave, -1e9) >= 3600:
        _ultimo_aviso[llave] = ahora
        print(
            f"[PLAUSIBILIDAD] Impresora {printer_id}: lectura 0 descartada en "
            f"{clave} (el contador ya habia superado 0)."
        )


def lectura_cero_invalida(connection, printer_id, clave, valor, oid=None):
    try:
        es_cero = valor is not None and float(valor) == 0
    except (TypeError, ValueError):
        return False
    if not es_cero or not es_clave_acumulada(clave):
        return False
    if hay_lectura_positiva_previa(connection, printer_id, clave, oid):
        avisar_descarte(printer_id, clave)
        return True
    return False


def filtrar_lecturas_cero_invalidas(connection, registros):
    """registros: tuplas (printer_id, metric_key, nombre, categoria, valor, ..., oid en la posicion 8)."""
    return [
        r for r in registros
        if not lectura_cero_invalida(connection, r[0], r[1], r[4], r[8])
    ]
