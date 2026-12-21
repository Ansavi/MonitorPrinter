
from app.services.snmp_table_service import snmp_walk


OID_SUPPLY_TABLE = "1.3.6.1.2.1.43.11.1.1"

COLUMNAS = {
    4: "clase",
    5: "tipo_snmp",
    6: "nombre",
    7: "unidad_snmp",
    8: "capacidad_maxima",
    9: "nivel",
}

CLASES_CONSUMIBLE = {
    1: "otro",
    2: "desconocido",
    3: "suministro_consumido",
    4: "recipiente_que_se_llena",
}

TIPOS_CONSUMIBLE = {
    1: "otro",
    2: "desconocido",
    3: "toner",
    4: "toner_residual",
    5: "tinta",
    6: "cartucho_tinta",
    7: "cinta_tinta",
    8: "tinta_residual",
    9: "unidad_fotoconductora",
    10: "revelador",
    11: "aceite_fusor",
    12: "cera_solida",
    13: "cinta_cera",
    14: "cera_residual",
    15: "fusor",
    16: "corona",
    17: "mecha_aceite_fusor",
    18: "unidad_limpieza",
    19: "almohadilla_limpieza_fusor",
    20: "unidad_transferencia",
    21: "cartucho_toner",
    22: "banda_limpieza_fusor",
}

UNIDADES_SNMP = {
    1: "otro",
    2: "desconocido",
    3: "diezmilesimas_pulgada",
    4: "micrometros",
    5: "caracteres",
    6: "lineas",
    7: "impresiones",
    8: "hojas",
    9: "filas_puntos",
    10: "horas",
    11: "milesimas_onza",
    12: "decimas_gramo",
    13: "centesimas_gramo",
    14: "decimas_mililitro",
    15: "centesimas_mililitro",
    16: "pies",
    17: "metros",
    18: "unidades",
    19: "porcentaje",
}


def convertir_entero(valor):
    try:
        return int(str(valor).strip())
    except (TypeError, ValueError):
        return None


def corregir_codificacion_texto(texto):
    """
    Intenta recuperar caracteres interpretados con una codificacion
    diferente, sin depender de la marca o modelo de la impresora.

    Solo aplica CP437 cuando un simbolo situado entre letras puede
    recuperarse como una letra. Si no hay evidencia suficiente,
    conserva el texto original.
    """

    if not isinstance(texto, str) or not texto:
        return texto

    try:
        candidato = texto.encode("latin-1").decode("cp437")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return texto

    caracteres_originales = list(texto)
    caracteres_candidatos = list(candidato)

    if len(caracteres_originales) != len(caracteres_candidatos):
        return texto

    corregido = False

    for indice in range(1, len(texto) - 1):
        original = caracteres_originales[indice]
        convertido = caracteres_candidatos[indice]

        anterior = caracteres_originales[indice - 1]
        siguiente = caracteres_originales[indice + 1]

        if (
            not original.isalpha()
            and convertido.isalpha()
            and anterior.isalpha()
            and siguiente.isalpha()
        ):
            caracteres_originales[indice] = convertido
            corregido = True

    if corregido:
        return "".join(caracteres_originales)

    return texto


def interpretar_tabla(datos):
    """
    Organiza Printer-MIB por indice de dispositivo
    e indice de consumible.
    """

    consumibles = {}
    prefijo = OID_SUPPLY_TABLE + "."

    for registro in datos:
        oid = registro.get("oid", "")

        if not oid.startswith(prefijo):
            continue

        partes = oid[len(prefijo):].split(".")

        if len(partes) != 3:
            continue

        try:
            columna = int(partes[0])
            indice_dispositivo = int(partes[1])
            indice_suministro = int(partes[2])
        except ValueError:
            continue

        if columna not in COLUMNAS:
            continue

        nombre_campo = COLUMNAS[columna]
        clave = (indice_dispositivo, indice_suministro)

        if clave not in consumibles:
            consumibles[clave] = {
                "indice_dispositivo": indice_dispositivo,
                "indice": indice_suministro,
            }

        valor = registro.get("valor", "")

        if nombre_campo == "nombre":
            consumibles[clave][nombre_campo] = (
                corregir_codificacion_texto(valor.strip())
            )
        else:
            consumibles[clave][nombre_campo] = convertir_entero(valor)

    return consumibles


def procesar_consumibles(tabla):
    resultado = []
    incompletos = 0

    campos_obligatorios = (
        "nombre",
        "clase",
        "unidad_snmp",
        "capacidad_maxima",
        "nivel",
    )

    for clave in sorted(tabla):
        datos = tabla[clave]
        nombre = datos.get("nombre", "")

        if not nombre:
            continue

        faltantes = [
            campo
            for campo in campos_obligatorios
            if datos.get(campo) is None or datos.get(campo) == ""
        ]

        clase = datos.get("clase")
        tipo_snmp = datos.get("tipo_snmp")
        capacidad = datos.get("capacidad_maxima")
        nivel = datos.get("nivel")
        unidad = datos.get("unidad_snmp")

        if capacidad is not None and capacidad <= 0:
            if "capacidad_maxima" not in faltantes:
                faltantes.append("capacidad_maxima")

        if nivel is not None and nivel < 0:
            if "nivel" not in faltantes:
                faltantes.append("nivel")

        if faltantes:
            porcentaje = None
            incompletos += 1
        else:
            porcentaje = min(
                100,
                round((nivel / capacidad) * 100)
            )

        tipo_consumible = TIPOS_CONSUMIBLE.get(
            tipo_snmp,
            f"tipo_{tipo_snmp}" if tipo_snmp is not None else "desconocido"
        )

        clase_descripcion = CLASES_CONSUMIBLE.get(
            clase,
            f"clase_{clase}" if clase is not None else "desconocido"
        )

        unidad_descripcion = UNIDADES_SNMP.get(
            unidad,
            f"unidad_{unidad}" if unidad is not None else "desconocida"
        )

        resultado.append({
            "indice_dispositivo": datos["indice_dispositivo"],
            "indice": datos["indice"],
            "nombre": nombre,
            "clase": clase,
            "clase_descripcion": clase_descripcion,
            "tipo_snmp": tipo_snmp,
            "tipo_consumible": tipo_consumible,
            "unidad_snmp": unidad,
            "unidad_descripcion": unidad_descripcion,
            "nivel": nivel,
            "capacidad_maxima": capacidad,
            "porcentaje": porcentaje,
            "tipo_porcentaje": "nivel_reportado",
            "interpretacion_porcentaje": "nivel_reportado_sobre_capacidad",
            "lectura_completa": len(faltantes) == 0,
            "campos_faltantes": faltantes,
        })

    return resultado, incompletos


async def consultar_suministros(ip, marca, modelo):
    """
    Consulta dinamicamente los consumibles mediante Printer-MIB.
    """

    resultado_snmp = await snmp_walk(
        ip,
        OID_SUPPLY_TABLE,
    )

    if not resultado_snmp.get("exito"):
        return {
            "exito": False,
            "ip": ip,
            "marca": marca,
            "modelo": modelo,
            "estado_compatibilidad": "SIN_RESPUESTA",
            "cantidad": 0,
            "suministros": [],
            "error": resultado_snmp.get(
                "error",
                "No fue posible consultar la tabla Printer-MIB.",
            ),
        }

    datos = resultado_snmp.get("datos", [])

    if not datos:
        return {
            "exito": False,
            "ip": ip,
            "marca": marca,
            "modelo": modelo,
            "estado_compatibilidad": "SIN_CONSUMIBLES",
            "cantidad": 0,
            "suministros": [],
            "error": (
                "La impresora respondio, pero no informo "
                "consumibles en Printer-MIB."
            ),
        }

    tabla = interpretar_tabla(datos)

    suministros, incompletos = procesar_consumibles(tabla)

    if not suministros:
        return {
            "exito": False,
            "ip": ip,
            "marca": marca,
            "modelo": modelo,
            "estado_compatibilidad": "SIN_CONSUMIBLES",
            "cantidad": 0,
            "suministros": [],
            "error": (
                "No se encontraron consumibles identificables "
                "en Printer-MIB."
            ),
        }

    cantidad_validos = sum(
        1
        for suministro in suministros
        if suministro["lectura_completa"]
    )

    estado = "PARCIAL" if incompletos else "COMPATIBLE"

    return {
        "exito": True,
        "ip": ip,
        "marca": marca,
        "modelo": modelo,
        "estado_compatibilidad": estado,
        "cantidad": len(suministros),
        "cantidad_validos": cantidad_validos,
        "cantidad_incompletos": incompletos,
        "suministros": suministros,
        "error": None,
    }
