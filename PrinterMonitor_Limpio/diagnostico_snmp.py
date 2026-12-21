# -*- coding: utf-8 -*-
"""
Diagnostico SNMP de una o varias impresoras (solo lectura, no modifica nada).

Uso, dentro de la carpeta PrinterMonitor_Limpio:
    python diagnostico_snmp.py 10.65.170.248 10.65.170.107 10.65.170.95
    python diagnostico_snmp.py 10.65.170.248 --raiz 1.3.6.1.4.1.1347
  (--raiz recorre el arbol OID indicado en lugar de los predeterminados)

Muestra y guarda en diagnostico_snmp_AAAAMMDD_HHMM.txt:
  - identidad del equipo (sysDescr, sysObjectID)
  - tabla estandar de suministros decodificada, con el motivo por el que un
    suministro no tiene porcentaje
  - contadores estandar (Printer-MIB) y contadores PWG (si existen)
  - contadores del fabricante (OID numericos) para localizar el desglose
    B/N y color, copias e impresiones
Envia el archivo generado para revisar cada equipo.
"""
import asyncio
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.services.snmp_table_service import snmp_walk

OID_SYS_DESCR = "1.3.6.1.2.1.1.1"
OID_SYS_OBJECT_ID = "1.3.6.1.2.1.1.2"
OID_HR_DEVICE_DESCR = "1.3.6.1.2.1.25.3.2.1.3"
OID_MARCADORES = "1.3.6.1.2.1.43.10.2.1"
OID_SUMINISTROS = "1.3.6.1.2.1.43.11.1.1"
OID_COLORANTES = "1.3.6.1.2.1.43.12.1.1"
OID_PWG = "1.3.6.1.4.1.2699.1"

# Subarboles de contadores ya conocidos; para otras marcas se recorre el arbol
# completo del fabricante (limitado a 1000 elementos por el propio sistema).
SUBARBOL_CONTADORES = {
    "367": "1.3.6.1.4.1.367.3.2.1.2.19.5.1.9",   # Ricoh
    "641": "1.3.6.1.4.1.641.6.4.2.1.1.4",        # Lexmark
}

TIPOS = {
    1: "otro", 2: "desconocido", 3: "toner", 4: "toner residual", 5: "tinta",
    6: "cartucho de tinta", 7: "cinta de tinta", 8: "tinta residual",
    9: "unidad fotoconductora", 10: "revelador", 11: "aceite de fusor",
    12: "cera solida", 13: "cinta de cera", 14: "cera residual", 15: "fusor",
    16: "corona", 17: "mecha de aceite", 18: "unidad de limpieza",
    19: "almohadilla de fusor", 20: "unidad de transferencia",
    21: "cartucho de toner", 22: "banda de limpieza",
}
TIPOS_TONER = {3, 5, 6, 21}
TIPOS_RESIDUAL = {4, 8, 14}
UNIDADES = {3: "diezmilesimas de pulgada", 4: "micrometros", 5: "caracteres",
            6: "lineas", 7: "impresiones", 8: "hojas", 9: "filas de puntos",
            10: "horas", 11: "milesimas de onza", 12: "decimas de gramo",
            13: "decimas de litro", 14: "decimas de mililitro",
            15: "decimas de onza", 16: "decimas de galon", 17: "mililitros"}


def entero(valor):
    try:
        return int(str(valor).strip())
    except (TypeError, ValueError):
        return None


def motivo_sin_porcentaje(nivel, capacidad):
    if nivel is None or capacidad is None:
        return "el equipo no informa nivel o capacidad"
    if nivel == -3:
        return "nivel -3: 'queda algo', el equipo no mide la cantidad"
    if nivel == -2:
        return "nivel -2: desconocido, el equipo no reporta el nivel"
    if nivel == -1:
        return "nivel -1: 'otro', sin medicion"
    if capacidad == -2:
        return "capacidad -2: desconocida, no se puede calcular el porcentaje"
    if capacidad == -1:
        return "capacidad -1: sin limite definido"
    if capacidad == 0:
        return "capacidad 0"
    return "dato no interpretable"


def tabla_a_filas(datos, base, columnas):
    """Agrupa una tabla SNMP en filas {indice: {columna: valor}}."""
    prefijo = base + "."
    filas = {}
    for dato in datos:
        oid = dato["oid"]
        if not oid.startswith(prefijo):
            continue
        partes = oid[len(prefijo):].split(".")
        if len(partes) < 2 or not partes[0].isdigit():
            continue
        columna = int(partes[0])
        if columna not in columnas:
            continue
        indice = ".".join(partes[1:])
        filas.setdefault(indice, {})[columna] = dato["valor"]
    return filas


async def obtener(ip, oid_base):
    """Primer valor del subarbol (mismo metodo que usa el descubrimiento)."""
    r = await snmp_walk(ip, oid_base)
    datos = r.get("datos") or []
    if datos:
        return str(datos[0].get("valor", "")).strip()
    return None


# Numero de empresa de los fabricantes mas comunes (se usa si sysObjectID
# no esta disponible: la marca sale del identificador IEEE 1284 que el
# equipo publica en el arbol PWG, "MFG:...").
EMPRESAS = {
    "kyocera": "1347", "ricoh": "367", "lexmark": "641", "hp": "11",
    "hewlett": "11", "xerox": "253", "canon": "1602", "brother": "2435",
}

# Subarboles a explorar cuando el fabricante no tiene uno ya conocido.
SUBARBOLES_EXTRA = {
    "1347": ["1.3.6.1.4.1.1347.42", "1.3.6.1.4.1.1347.43"],   # Kyocera
}


async def diagnosticar(ip, raices_manuales=None):
    L = []
    resumen = []
    L.append("=" * 72)
    L.append(f"EQUIPO {ip}")
    L.append("=" * 72)

    # ---- 1. identidad
    descr = await obtener(ip, OID_SYS_DESCR)
    objid = await obtener(ip, OID_SYS_OBJECT_ID)
    if descr is None and objid is None:
        L.append("SIN RESPUESTA SNMP (revisa IP, comunidad y que SNMP este activo).")
        resumen.append("NO RESPONDE SNMP")
        return L, resumen
    L.append(f"sysDescr    : {descr}")
    L.append(f"sysObjectID : {objid}")
    empresa = None
    if objid and "1.3.6.1.4.1." in objid:
        empresa = objid.split("1.3.6.1.4.1.", 1)[1].split(".")[0]
        L.append(f"fabricante (numero de empresa): {empresa}")
    hr = await snmp_walk(ip, OID_HR_DEVICE_DESCR)
    for d in (hr.get("datos") or [])[:3]:
        L.append(f"hrDeviceDescr: {d['valor']}")
    resumen.append("responde SNMP")

    # ---- 2. suministros
    L.append("")
    L.append("--- SUMINISTROS (tabla estandar Printer-MIB prtMarkerSupplies)")
    sup = await snmp_walk(ip, OID_SUMINISTROS)
    datos_sup = sup.get("datos") or []
    col = await snmp_walk(ip, OID_COLORANTES)
    colorantes = tabla_a_filas(col.get("datos") or [], OID_COLORANTES, {1, 2, 3, 4, 5})
    nombres_color = {i.split(".")[-1]: f.get(4, "") for i, f in colorantes.items()}

    if not datos_sup:
        L.append("El equipo NO devuelve la tabla de suministros "
                 f"({sup.get('error') or 'tabla vacia'}).")
        L.append("-> No se puede mostrar estado de toner por el estandar; "
                 "habria que usar OID del fabricante.")
        resumen.append("SIN tabla de suministros")
    else:
        filas = tabla_a_filas(datos_sup, OID_SUMINISTROS, set(range(1, 10)))
        info = []
        for indice, f in sorted(filas.items(), key=lambda x: [int(p) for p in x[0].split(".")]):
            tipo = entero(f.get(5))
            nivel = entero(f.get(9))
            cap = entero(f.get(8))
            pct = None
            if nivel is not None and cap is not None and nivel >= 0 and cap > 0:
                pct = round(min(100, nivel * 100 / cap))
            colorante = nombres_color.get(str(entero(f.get(3))), "")
            info.append((indice, f, tipo, nivel, cap, pct, colorante))
            L.append(f"  #{indice}  {f.get(6, '(sin nombre)')}")
            L.append(f"       tipo={tipo} ({TIPOS.get(tipo, '?')}) | colorante={colorante or '-'} | "
                     f"unidad={UNIDADES.get(entero(f.get(7)), entero(f.get(7)))} | "
                     f"capacidad={cap} | nivel={nivel} | porcentaje={pct if pct is not None else 'SIN DATO'}")
            if pct is None:
                L.append(f"       sin porcentaje: {motivo_sin_porcentaje(nivel, cap)}")

        residuales = [i for i in info if i[2] in TIPOS_RESIDUAL
                      or "waste" in str(i[1].get(6, "")).lower()
                      or "residual" in str(i[1].get(6, "")).lower()]
        resto = [i for i in info if i not in residuales]
        L.append("")
        L.append(f"  Suministros: {len(info)} | residual(es): {len(residuales)} | otros: {len(resto)}")
        if len(info) == 2 and len(residuales) == 1:
            otro = resto[0]
            if otro[5] is not None:
                L.append(f"  REGLA 2 SUMINISTROS: el otro ('{otro[1].get(6)}') tiene porcentaje "
                         f"({otro[5]}%): se asume TONER.")
            else:
                L.append(f"  REGLA 2 SUMINISTROS: el otro ('{otro[1].get(6)}') NO tiene porcentaje: "
                         "no se puede asumir toner con dato.")
        con_pct = sum(1 for i in info if i[5] is not None)
        resumen.append(f"suministros: {len(info)} ({con_pct} con porcentaje)")

    # ---- 3. contadores estandar
    L.append("")
    L.append("--- CONTADOR GENERAL (Printer-MIB prtMarkerTable)")
    mar = await snmp_walk(ip, OID_MARCADORES)
    filas_m = tabla_a_filas(mar.get("datos") or [], OID_MARCADORES, {2, 3, 4})
    if not filas_m:
        L.append("El equipo NO devuelve la tabla de marcadores "
                 f"({mar.get('error') or 'tabla vacia'}).")
        resumen.append("SIN contador general estandar")
    else:
        for indice, f in sorted(filas_m.items()):
            L.append(f"  marcador {indice}: contador de vida={f.get(4)} | "
                     f"unidad codigo={f.get(3)} | tecnologia={f.get(2)}")
        resumen.append(f"contador general: {len(filas_m)} marcador(es)")

    # ---- 4. PWG
    L.append("")
    L.append("--- CONTADORES PWG (estandar de copias/impresiones B/N y color)")
    pwg = await snmp_walk(ip, OID_PWG)
    d_pwg = pwg.get("datos") or []
    if not d_pwg:
        L.append("El equipo NO implementa el arbol PWG (2699).")
        resumen.append("sin PWG")
    else:
        L.append(f"Responde con {len(d_pwg)} objetos. Primeros 40:")
        for d in d_pwg[:40]:
            L.append(f"  {d['oid']} = {d['valor']}")
        tiene_contadores = any(d["oid"].startswith("1.3.6.1.4.1.2699.1.3.") for d in d_pwg)
        L.append("NOTA: este arbol (2699.1.2) corresponde al monitor de puertos de la impresora; "
                 + ("tambien aparecen contadores PWG (2699.1.3)." if tiene_contadores
                    else "NO incluye los contadores PWG (2699.1.3)."))
        resumen.append(f"PWG: {len(d_pwg)} objetos, contadores PWG: {'si' if tiene_contadores else 'no'}")

    # ---- 5. fabricante
    L.append("")
    L.append("--- CONTADORES DEL FABRICANTE (para hallar copias/impresiones B/N y color)")
    if not empresa:
        import re
        for d in d_pwg:
            m = re.search(r"MFG:([^;]+);", str(d["valor"]))
            if m:
                marca = m.group(1).strip().lower()
                for clave, num in EMPRESAS.items():
                    if clave in marca:
                        empresa = num
                        L.append(f"(fabricante deducido del identificador 1284: {m.group(1)} -> empresa {num})")
                        break
                break
    if not empresa:
        L.append("No se pudo identificar el numero de empresa del fabricante.")
    else:
        raices = ([SUBARBOL_CONTADORES[empresa]] if empresa in SUBARBOL_CONTADORES
                  else SUBARBOLES_EXTRA.get(empresa, [f"1.3.6.1.4.1.{empresa}"]))
        if raices_manuales:
            raices = list(raices_manuales)
            L.append("(arboles indicados con --raiz)")
        total_num = 0
        for raiz in raices:
            L.append(f"Arbol consultado: {raiz}")
            fab = await snmp_walk(ip, raiz)
            d_fab = fab.get("datos") or []
            numericos = [d for d in d_fab if str(d["valor"]).strip().lstrip("-").isdigit()]
            total_num += len(numericos)
            aviso = " (posible corte: el recorrido se limita a 1000 objetos)" if len(d_fab) >= 1000 else ""
            L.append(f"Objetos: {len(d_fab)}{aviso} | con valor numerico: {len(numericos)}")
            if not d_fab:
                L.append(f"  sin datos ({fab.get('error') or 'arbol vacio'})")
            for d in numericos[:400]:
                L.append(f"  {d['oid']} = {d['valor']}")
            if len(numericos) > 400:
                L.append(f"  ... {len(numericos) - 400} mas")
        resumen.append(f"fabricante {empresa}: {total_num} valores numericos")

    return L, resumen


async def principal(ips, raices_manuales=None):
    salida = []
    resumenes = {}
    for ip in ips:
        print(f"Consultando {ip} ...", flush=True)
        try:
            lineas, resumen = await diagnosticar(ip, raices_manuales)
        except Exception as error:
            lineas = [f"EQUIPO {ip}", f"ERROR inesperado: {error}"]
            resumen = [f"ERROR: {error}"]
        salida.extend(lineas + [""])
        resumenes[ip] = resumen

    salida.append("=" * 72)
    salida.append("RESUMEN")
    salida.append("=" * 72)
    for ip, r in resumenes.items():
        salida.append(f"{ip}: " + " | ".join(r))

    texto = "\n".join(salida)
    nombre = f"diagnostico_snmp_{datetime.now():%Y%m%d_%H%M}.txt"
    Path(nombre).write_text(texto, encoding="utf-8")
    print("\n" + texto)
    print(f"\nArchivo guardado: {nombre}")


if __name__ == "__main__":
    argumentos = sys.argv[1:]
    raices, ips = [], []
    i = 0
    while i < len(argumentos):
        if argumentos[i] == "--raiz" and i + 1 < len(argumentos):
            raices.append(argumentos[i + 1].strip("."))
            i += 2
        else:
            ips.append(argumentos[i])
            i += 1
    if not ips:
        sys.exit("Uso: python diagnostico_snmp.py IP [IP ...] [--raiz OID ...]")
    asyncio.run(principal(ips, raices or None))
