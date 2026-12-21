# -*- coding: utf-8 -*-
"""
Contraste de contadores contra el panel de cada impresora (solo lectura).

Responde: "el contador que muestra el sistema, ¿coincide con el real?" y, si no,
busca por SNMP que contador del equipo SI coincide con lo que muestra el panel.

Uso, dentro de la carpeta PrinterMonitor_Limpio (junto a diagnostico_snmp.py):

  1) Crear la plantilla con todas las impresoras registradas:
        python contraste_contadores.py --plantilla
     Genera contraste_plantilla.csv. Ábrelo en Excel y completa, para cada
     equipo, lo que muestra su panel o su página web:
        panel_total, panel_copias, panel_impresiones   (los que puedas)
     Hazlo con el equipo en reposo y anotando la hora.

  2) Comparar:
        python contraste_contadores.py contraste_plantilla.csv
     Muestra, por equipo: contador estándar, desviación respecto al panel, y
     los OID del equipo cuyo valor coincide con el panel (los candidatos para
     un perfil). Guarda contraste_resultado_AAAAMMDD_HHMM.csv.

Opcional:  --raiz OID  agrega un árbol a explorar (por ejemplo para HP:
           --raiz 1.3.6.1.4.1.11.2.3.9.4.2)
           --volcar  guarda, por equipo, TODOS los contadores numéricos leídos
           (contraste_oid_IP.csv) para poder analizarlos después.

Cuando el estándar se desvía del panel, además busca qué contador del equipo
vale exactamente esa diferencia (por ejemplo, hojas impresas a doble cara):
eso suele explicar por qué el estándar cuenta de más.
"""
import asyncio
import csv
import itertools
import re
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.services.snmp_table_service import snmp_walk

try:
    from diagnostico_snmp import (
        EMPRESAS,
        OID_SYS_OBJECT_ID,
        SUBARBOL_CONTADORES,
        SUBARBOLES_EXTRA,
        obtener,
    )
except ImportError:
    sys.exit("Falta diagnostico_snmp.py en esta carpeta.")

OID_ESTANDAR = "1.3.6.1.2.1.43.10.2.1.4"
OID_PWG_ID = "1.3.6.1.4.1.2699.1.2.1.2.1.1.3"

# Arboles de exploracion por fabricante cuando no hay uno conocido.
RAICES_HP = ["1.3.6.1.4.1.11.2.3.9.4.2"]

TOLERANCIA_ALINEADO = 0.5   # % para considerar alineado
TOLERANCIA_CERCANO = 2.0    # %


def entero(texto):
    """'252,071' / '252.071' / ' 1 755 ' -> 252071 / 252071 / 1755."""
    digitos = re.sub(r"\D", "", str(texto or ""))
    return int(digitos) if digitos else None


def desviacion(snmp, panel):
    if snmp is None or not panel:
        return None
    return (snmp - panel) * 100.0 / panel


def veredicto(pct):
    if pct is None:
        return "SIN DATO"
    if abs(pct) <= TOLERANCIA_ALINEADO:
        return "ALINEADO"
    if abs(pct) <= TOLERANCIA_CERCANO:
        return "CERCANO"
    return "DESVIADO"


def coincidencias(valores, objetivo, max_resultados=6):
    """OID cuyo valor coincide con el panel (tolerancia 0,3 % o 5 unidades)."""
    if not objetivo:
        return []
    tolerancia = max(5, objetivo * 0.003)
    hallados = [(oid, v) for oid, v in valores.items() if abs(v - objetivo) <= tolerancia]
    hallados.sort(key=lambda x: abs(x[1] - objetivo))
    return hallados[:max_resultados]


def pares_que_suman(valores, objetivo, max_resultados=4, limite=350):
    """Dos contadores que suman el total del panel (p. ej. copias + impresiones)."""
    if not objetivo:
        return []
    tolerancia = max(5, objetivo * 0.003)
    candidatos = [(o, v) for o, v in valores.items() if 0 < v < objetivo][:limite]
    salida = []
    for (a, va), (b, vb) in itertools.combinations(candidatos, 2):
        if abs(va + vb - objetivo) <= tolerancia:
            salida.append((a, va, b, vb))
            if len(salida) >= max_resultados:
                break
    return salida


async def numericos(ip, raiz):
    r = await snmp_walk(ip, raiz)
    salida = {}
    for d in r.get("datos") or []:
        texto = str(d["valor"]).strip()
        if re.fullmatch(r"-?\d+", texto):
            salida[d["oid"]] = int(texto)
    return salida, len(r.get("datos") or [])


async def raices_fabricante(ip, raices_extra):
    objid = await obtener(ip, OID_SYS_OBJECT_ID) or ""
    empresa = None
    if "1.3.6.1.4.1." in objid:
        empresa = objid.split("1.3.6.1.4.1.", 1)[1].split(".")[0]
    if not empresa:
        r = await snmp_walk(ip, OID_PWG_ID)
        for d in r.get("datos") or []:
            m = re.search(r"MFG:([^;]+);", str(d["valor"]))
            if m:
                for clave, num in EMPRESAS.items():
                    if clave in m.group(1).lower():
                        empresa = num
    if raices_extra:
        return empresa, list(raices_extra)
    if empresa in SUBARBOL_CONTADORES:
        return empresa, [SUBARBOL_CONTADORES[empresa]]
    if empresa in SUBARBOLES_EXTRA:
        return empresa, list(SUBARBOLES_EXTRA[empresa])
    if empresa == "11":
        return empresa, list(RAICES_HP)
    return empresa, ([f"1.3.6.1.4.1.{empresa}"] if empresa else [])


async def leer_equipo(ip, raices_extra=None):
    """Lee el contador estandar y los contadores numericos del fabricante."""
    resultado = {"ip": ip, "estandar": None, "empresa": None, "vendor": {}, "arboles": []}

    est, _ = await numericos(ip, OID_ESTANDAR)
    if est:
        resultado["estandar"] = est

    empresa, raices = await raices_fabricante(ip, raices_extra)
    resultado["empresa"] = empresa
    for raiz in raices:
        valores, total = await numericos(ip, raiz)
        resultado["arboles"].append((raiz, total, len(valores)))
        resultado["vendor"].update(valores)

    # Si el arbol conocido no trajo nada util, se explora el arbol completo del fabricante.
    if empresa and not resultado["vendor"] and not raices_extra:
        raiz = f"1.3.6.1.4.1.{empresa}"
        valores, total = await numericos(ip, raiz)
        resultado["arboles"].append((raiz, total, len(valores)))
        resultado["vendor"].update(valores)

    # perfil de contadores (si v9 esta instalado)
    resultado["perfil"] = None
    try:
        from app.services import perfiles_service as ps
        perfiles = ps.cargar_perfiles()
        perfil, _definitivo = await ps.detectar_perfil(ip, perfiles)
        if perfil:
            general = None
            if perfil.get("contador_general"):
                estado, valor = await ps.sondear(ip, perfil["contador_general"])
                general = valor if estado == "ok" else None
            resultado["perfil"] = {"nombre": perfil["nombre"], "general": general}
    except Exception:
        pass
    return resultado


def valor_estandar(est):
    """Un solo marcador -> su valor; varios -> la suma (con aviso)."""
    if not est:
        return None, ""
    valores = list(est.values())
    if len(valores) == 1:
        return valores[0], ""
    return sum(valores), f" (suma de {len(valores)} marcadores)"


def analizar(fila, lectura):
    """Une lo que el usuario anoto del panel con lo leido por SNMP."""
    panel_total = entero(fila.get("panel_total"))
    panel_copias = entero(fila.get("panel_copias"))
    panel_imp = entero(fila.get("panel_impresiones"))

    est_valor, nota = valor_estandar(lectura["estandar"])
    pct_est = desviacion(est_valor, panel_total)

    perfil_valor = lectura["perfil"]["general"] if lectura["perfil"] else None
    pct_perfil = desviacion(perfil_valor, panel_total)

    todos = dict(lectura["vendor"])
    exactos_total = coincidencias(todos, panel_total)
    suman = pares_que_suman(todos, panel_total) if not exactos_total else []
    exactos_copias = coincidencias(todos, panel_copias)
    exactos_imp = coincidencias(todos, panel_imp)

    # Si el estandar se pasa del panel, busca el contador que vale esa diferencia.
    diferencia = None
    coincide_dif = []
    if est_valor is not None and panel_total and est_valor - panel_total > 0 \
            and pct_est is not None and abs(pct_est) > TOLERANCIA_ALINEADO:
        diferencia = est_valor - panel_total
        coincide_dif = coincidencias(todos, diferencia)

    if panel_total is None:
        recomendacion = "Completa panel_total para poder comparar."
    elif lectura["perfil"] and pct_perfil is not None and abs(pct_perfil) <= TOLERANCIA_ALINEADO:
        recomendacion = "El perfil del fabricante ya esta alineado con el panel."
    elif pct_est is not None and abs(pct_est) <= TOLERANCIA_ALINEADO:
        recomendacion = "El contador estandar esta alineado: no hace falta perfil."
    elif exactos_total:
        recomendacion = ("Estandar desviado. Candidato para el perfil: "
                         f"{exactos_total[0][0]} = {exactos_total[0][1]}")
    elif coincide_dif:
        recomendacion = (f"Estandar desviado en {diferencia}. El OID {coincide_dif[0][0]} "
                         f"vale {coincide_dif[0][1]} (la misma diferencia): el panel parece ser "
                         "estandar - ese contador (p. ej. hojas a doble cara u otras paginas).")
    elif suman:
        a, va, b, vb = suman[0]
        recomendacion = f"Estandar desviado. El total del panel = {a} ({va}) + {b} ({vb})"
    else:
        recomendacion = "Estandar desviado y ningun OID coincide: hacer prueba_contadores.py"

    return {
        "panel_total": panel_total, "panel_copias": panel_copias, "panel_impresiones": panel_imp,
        "estandar": est_valor, "nota_estandar": nota, "pct_estandar": pct_est,
        "veredicto_estandar": veredicto(pct_est),
        "perfil": lectura["perfil"]["nombre"] if lectura["perfil"] else "",
        "perfil_valor": perfil_valor, "pct_perfil": pct_perfil,
        "coincide_total": exactos_total, "suman_total": suman,
        "coincide_copias": exactos_copias, "coincide_impresiones": exactos_imp,
        "diferencia": diferencia, "coincide_diferencia": coincide_dif,
        "recomendacion": recomendacion,
    }


def formato_pct(pct):
    return "—" if pct is None else f"{pct:+.1f} %"


def lineas_equipo(fila, lectura, a):
    L = [f"{fila['ip']}  {fila.get('marca', '')} {fila.get('modelo', '')}  ({fila.get('nombre', '')})"]
    if lectura["estandar"] is None and not lectura["vendor"]:
        L.append("   SIN RESPUESTA SNMP")
        return L
    L.append(f"   Panel        : total {a['panel_total'] or '-'} | copias {a['panel_copias'] or '-'} | impresiones {a['panel_impresiones'] or '-'}")
    L.append(f"   SNMP estandar: {a['estandar']}{a['nota_estandar']}  -> {formato_pct(a['pct_estandar'])}  [{a['veredicto_estandar']}]")
    if a["perfil"]:
        L.append(f"   Perfil       : {a['perfil']} = {a['perfil_valor']}  -> {formato_pct(a['pct_perfil'])}")
    for titulo, lista in (("total", a["coincide_total"]), ("copias", a["coincide_copias"]), ("impresiones", a["coincide_impresiones"])):
        if lista:
            L.append(f"   OID que coinciden con el {titulo} del panel: " + "; ".join(f"{o.replace('1.3.6.1.4.1.', '')}={v}" for o, v in lista))
    if a["coincide_diferencia"]:
        L.append(f"   OID que valen la diferencia estandar - panel ({a['diferencia']}): "
                 + "; ".join(f"{o.replace('1.3.6.1.4.1.', '')}={v}" for o, v in a["coincide_diferencia"]))
    for a1, va, b1, vb in a["suman_total"][:2]:
        L.append(f"   Dos OID que suman el total del panel: {a1.replace('1.3.6.1.4.1.', '')}={va} + {b1.replace('1.3.6.1.4.1.', '')}={vb}")
    arboles = "; ".join(f"{r.replace('1.3.6.1.4.1.', '')} ({n} objetos, {m} numericos)" for r, n, m in lectura["arboles"])
    L.append(f"   Arboles explorados: {arboles or 'ninguno'}")
    L.append(f"   >> {a['recomendacion']}")
    return L


def crear_plantilla():
    from app.database import get_connection
    with get_connection() as con:
        filas = con.execute("SELECT nombre, ip, marca, modelo, sede FROM printers ORDER BY sede, nombre").fetchall()
    nombre = "contraste_plantilla.csv"
    with open(nombre, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["ip", "nombre", "marca", "modelo", "sede", "panel_total", "panel_copias", "panel_impresiones", "hora_lectura_panel"])
        for r in filas:
            w.writerow([r["ip"], r["nombre"], r["marca"], r["modelo"], r["sede"], "", "", "", ""])
    print(f"Plantilla creada: {nombre} ({len(filas)} equipos). Completa las columnas panel_*.")


def leer_csv(ruta):
    texto = Path(ruta).read_text(encoding="utf-8-sig")
    try:
        dialecto = csv.Sniffer().sniff(texto.splitlines()[0], delimiters=",;\t")
    except csv.Error:
        dialecto = csv.excel
    return list(csv.DictReader(texto.splitlines(), dialect=dialecto))


def volcar_contadores(ip, lectura):
    nombre = f"contraste_oid_{ip}.csv"
    with open(nombre, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["oid", "valor", "origen"])
        for oid, v in sorted((lectura["estandar"] or {}).items()):
            w.writerow([oid, v, "estandar"])
        for oid, v in sorted(lectura["vendor"].items(), key=lambda x: [int(p) for p in x[0].split(".")]):
            w.writerow([oid, v, "fabricante"])
    return nombre


async def principal(ruta, raices_extra=None, volcar=False):
    filas = [f for f in leer_csv(ruta) if (f.get("ip") or "").strip()]
    salida, resumen = [], []
    for fila in filas:
        ip = fila["ip"].strip()
        print(f"Consultando {ip} ...", flush=True)
        try:
            lectura = await leer_equipo(ip, raices_extra)
            a = analizar(fila, lectura)
        except Exception as error:
            lectura, a = {"estandar": None, "vendor": {}, "arboles": [], "perfil": None}, None
            salida.append(f"{ip}: ERROR {error}")
            resumen.append((fila, None))
            continue
        salida.extend(lineas_equipo(fila, lectura, a) + [""])
        resumen.append((fila, a))
        if volcar:
            print(f"   volcado: {volcar_contadores(ip, lectura)}")

    cab = f"{'IP':16}{'MARCA':10}{'PANEL':>10}{'ESTANDAR':>11}{'DESV.':>9}  VEREDICTO"
    salida += ["=" * 70, "RESUMEN", "=" * 70, cab]
    for fila, a in resumen:
        if a is None:
            salida.append(f"{fila['ip']:16}{(fila.get('marca') or '')[:9]:10}{'—':>10}{'—':>11}{'—':>9}  ERROR")
            continue
        salida.append(f"{fila['ip']:16}{(fila.get('marca') or '')[:9]:10}{str(a['panel_total'] or '-'):>10}{str(a['estandar'] if a['estandar'] is not None else '-'):>11}{formato_pct(a['pct_estandar']):>9}  {a['veredicto_estandar']}")
    texto = "\n".join(salida)
    marca = f"{datetime.now():%Y%m%d_%H%M}"
    Path(f"contraste_resultado_{marca}.txt").write_text(texto, encoding="utf-8")
    with open(f"contraste_resultado_{marca}.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["ip", "marca", "modelo", "panel_total", "estandar", "desv_estandar_pct", "veredicto", "perfil", "perfil_valor", "desv_perfil_pct", "recomendacion"])
        for fila, a in resumen:
            if a:
                w.writerow([fila["ip"], fila.get("marca"), fila.get("modelo"), a["panel_total"], a["estandar"],
                            "" if a["pct_estandar"] is None else round(a["pct_estandar"], 2), a["veredicto_estandar"],
                            a["perfil"], a["perfil_valor"], "" if a["pct_perfil"] is None else round(a["pct_perfil"], 2), a["recomendacion"]])
    print("\n" + texto)
    print(f"\nGuardado: contraste_resultado_{marca}.txt y .csv")


if __name__ == "__main__":
    args = sys.argv[1:]
    raices, archivos, i = [], [], 0
    volcar = "--volcar" in args
    while i < len(args):
        if args[i] == "--raiz" and i + 1 < len(args):
            raices.append(args[i + 1].strip(".")); i += 2
        elif args[i] == "--volcar":
            i += 1
        else:
            archivos.append(args[i]); i += 1
    if "--plantilla" in archivos:
        crear_plantilla()
    elif archivos:
        asyncio.run(principal(archivos[0], raices or None, volcar))
    else:
        sys.exit("Uso: python contraste_contadores.py --plantilla   |   python contraste_contadores.py archivo.csv [--raiz OID] [--volcar]")
