# -*- coding: utf-8 -*-
"""
Prueba fisica para identificar que contador del equipo es cada cosa
(copias, impresiones, B/N, color). Solo lectura: no modifica nada.

Uso, dentro de la carpeta PrinterMonitor_Limpio (junto a diagnostico_snmp.py):
    python prueba_contadores.py 10.65.170.107

El script toma una lectura, te pide hacer copias de prueba, toma otra y
muestra que contadores subieron y cuanto. Luego repite con impresiones.
Como cada fase usa una cantidad distinta de paginas, el contador que sube
exactamente esa cantidad queda identificado.

Recomendaciones:
  - Hazlo cuando nadie mas este usando el equipo (si no, se mezclan numeros).
  - Copias e impresiones a UNA cara, en blanco y negro.
  - Opcional:  --color  agrega una fase de copias y otra de impresiones a color.
Genera prueba_contadores_IP_FECHA.txt con el resultado.
"""
import asyncio
import re
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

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

from app.services.snmp_table_service import snmp_walk

OID_ESTANDAR = "1.3.6.1.2.1.43.10.2.1"

# paginas de cada fase (distintas para no confundir un contador con otro)
FASES_BN = [("COPIAS en blanco y negro", 3), ("IMPRESIONES en blanco y negro", 5)]
FASES_COLOR = [("COPIAS a color", 2), ("IMPRESIONES a color", 4)]

# Se omiten los contadores de uso del propio equipo que cambian solos
# (horas encendido, memoria, etc.) mostrando solo aumentos pequenos y enteros.
MAX_DELTA = 500


async def raices_del_equipo(ip):
    objid = await obtener(ip, OID_SYS_OBJECT_ID) or ""
    empresa = None
    if "1.3.6.1.4.1." in objid:
        empresa = objid.split("1.3.6.1.4.1.", 1)[1].split(".")[0]
    if not empresa:
        return [OID_ESTANDAR], None
    raices = ([SUBARBOL_CONTADORES[empresa]] if empresa in SUBARBOL_CONTADORES
              else SUBARBOLES_EXTRA.get(empresa, [f"1.3.6.1.4.1.{empresa}"]))
    return [OID_ESTANDAR] + raices, empresa


async def tomar_lectura(ip, raices):
    valores = {}
    for raiz in raices:
        r = await snmp_walk(ip, raiz)
        for d in r.get("datos") or []:
            texto = str(d["valor"]).strip()
            if re.fullmatch(r"-?\d+", texto):
                valores[d["oid"]] = int(texto)
    return valores


def comparar(antes, despues, cantidad):
    cambios = []
    for oid, nuevo in despues.items():
        if oid in antes and nuevo != antes[oid]:
            delta = nuevo - antes[oid]
            if 0 < delta <= MAX_DELTA:
                cambios.append((oid, antes[oid], nuevo, delta))
    cambios.sort(key=lambda x: [int(p) for p in x[0].split(".")])
    return cambios


def informe_fase(titulo, cantidad, cambios):
    L = [f"--- {titulo}: se hicieron {cantidad} pagina(s)"]
    if not cambios:
        L.append("  Ningun contador cambio. Revisa que se hayan hecho las paginas.")
        return L
    exactos = [c for c in cambios if c[3] == cantidad]
    otros = [c for c in cambios if c[3] != cantidad]
    L.append(f"  Contadores que subieron EXACTAMENTE {cantidad} (candidatos):")
    for oid, a, d, delta in exactos or []:
        L.append(f"    {oid}: {a} -> {d}  (+{delta})")
    if not exactos:
        L.append("    (ninguno)")
    if otros:
        L.append("  Otros contadores que tambien cambiaron (total, hojas, caras, etc.):")
        for oid, a, d, delta in otros[:40]:
            L.append(f"    {oid}: {a} -> {d}  (+{delta})")
    return L


async def principal(ip, con_color, entrada=input):
    fases = FASES_BN + (FASES_COLOR if con_color else [])
    raices, empresa = await raices_del_equipo(ip)
    print(f"Equipo {ip} | fabricante: {empresa or 'no identificado'} | arboles: {len(raices)}")
    salida = [f"PRUEBA DE CONTADORES {ip}  {datetime.now():%Y-%m-%d %H:%M}",
              f"fabricante (empresa): {empresa}", ""]

    print("Tomando lectura inicial (puede tardar unos segundos)...", flush=True)
    anterior = await tomar_lectura(ip, raices)
    if not anterior:
        sys.exit("No se obtuvieron contadores del equipo. Revisa IP y SNMP.")
    print(f"Lectura inicial: {len(anterior)} contadores.")

    for titulo, cantidad in fases:
        entrada(f"\n>>> Haz ahora {cantidad} {titulo} (1 hoja cada una) "
                "y cuando termine, presiona Enter... ")
        print("Leyendo contadores...", flush=True)
        actual = await tomar_lectura(ip, raices)
        lineas = informe_fase(titulo, cantidad, comparar(anterior, actual, cantidad))
        salida.extend(lineas + [""])
        print("\n".join(lineas))
        anterior = actual

    texto = "\n".join(salida)
    nombre = f"prueba_contadores_{ip}_{datetime.now():%Y%m%d_%H%M}.txt"
    Path(nombre).write_text(texto, encoding="utf-8")
    print(f"\nArchivo guardado: {nombre}")
    print("Envia ese archivo para identificar cada contador.")


if __name__ == "__main__":
    argumentos = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not argumentos:
        sys.exit("Uso: python prueba_contadores.py IP [--color]")
    asyncio.run(principal(argumentos[0], "--color" in sys.argv))
