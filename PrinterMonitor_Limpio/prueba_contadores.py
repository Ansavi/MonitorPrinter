# -*- coding: utf-8 -*-
"""
Prueba fisica para identificar que contador del equipo es cada cosa
(copias, impresiones, B/N, color). Solo lectura: no modifica nada.

Uso, dentro de la carpeta PrinterMonitor_Limpio (junto a diagnostico_snmp.py):
    python prueba_contadores.py 10.65.170.107

Pasos (el script te los indica):
  0. Reposo: espera 45 s SIN imprimir para detectar relojes internos y
     contadores que cambian solos (otros usuarios usando el equipo).
  1. Haces 10 COPIAS (1 hoja cada una, a una cara, blanco y negro).
  2. Haces una IMPRESION de 20 PAGINAS (a una cara, blanco y negro).
Despues de cada fase el script espera hasta 4 minutos leyendo el equipo
cada 20 s, porque algunos equipos actualizan sus contadores con retraso.

Reglas del analisis:
  - Los contadores que suben igual que los segundos transcurridos se descartan
    (son relojes, no paginas).
  - Los que cambian en el reposo se marcan como "cambia solo".
  - El contador que sube EXACTAMENTE la cantidad de paginas queda como candidato.
Opcional:  --color  agrega fases de color (6 copias y 12 impresiones).
Genera prueba_contadores_IP_FECHA.txt con el resultado.
"""
import asyncio
import re
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    from diagnostico_snmp import (
        OID_SYS_OBJECT_ID,
        SUBARBOL_CONTADORES,
        SUBARBOLES_EXTRA,
        obtener,
    )
except ImportError:
    sys.exit("Falta diagnostico_snmp.py en esta carpeta.")

from app.services.snmp_table_service import snmp_walk

OID_ESTANDAR = "1.3.6.1.2.1.43.10.2.1"

FASES_BN = [("COPIAS en blanco y negro", 10, "copias de 1 hoja cada una"),
            ("IMPRESION en blanco y negro", 20, "paginas en UN solo documento")]
FASES_COLOR = [("COPIAS a color", 6, "copias de 1 hoja cada una"),
               ("IMPRESION a color", 12, "paginas en UN solo documento")]

REPOSO_SEG = 45
INTERVALO_SEG = 20
ESPERA_MAX_SEG = 240
MAX_DELTA = 2000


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


def es_reloj(delta, transcurrido):
    """Un contador que sube igual que los segundos transcurridos es un reloj."""
    return abs(delta - transcurrido) <= max(6, transcurrido * 0.08)


def cambios_entre(antes, despues, transcurrido, ignorar=()):
    """Contadores que subieron, sin relojes ni los marcados para ignorar."""
    cambios, relojes = [], []
    for oid, nuevo in despues.items():
        if oid not in antes or nuevo == antes[oid] or oid in ignorar:
            continue
        delta = nuevo - antes[oid]
        if delta <= 0 or delta > MAX_DELTA:
            continue
        if es_reloj(delta, transcurrido):
            relojes.append(oid)
        else:
            cambios.append((oid, antes[oid], nuevo, delta))
    cambios.sort(key=lambda x: [int(p) for p in x[0].split(".")])
    return cambios, relojes


async def reposo(ip, raices, dormir, ahora):
    print(f"\nFase 0: reposo. NO imprimas ni copies durante {REPOSO_SEG} s...", flush=True)
    a = await tomar_lectura(ip, raices)
    t_a = ahora()
    await dormir(REPOSO_SEG)
    b = await tomar_lectura(ip, raices)
    cambios, relojes = cambios_entre(a, b, ahora() - t_a)
    solos = {c[0] for c in cambios}
    return b, ahora(), solos, set(relojes)


async def fase(ip, raices, base, t_base, solos, relojes_conocidos, cantidad, dormir, ahora):
    """Tras hacer las paginas: lee cada 20 s hasta que los contadores se estabilicen."""
    t_enter = ahora()
    actual = await tomar_lectura(ip, raices)
    primera = {}
    estables = 0
    while True:
        cambios, relojes = cambios_entre(base, actual, ahora() - t_base,
                                         ignorar=relojes_conocidos)
        for c in cambios:
            primera.setdefault(c[0], ahora() - t_enter)
        transcurrido = ahora() - t_enter
        if (cambios and estables >= 2) or transcurrido >= ESPERA_MAX_SEG:
            break
        previo = actual
        await dormir(INTERVALO_SEG)
        actual = await tomar_lectura(ip, raices)
        nuevos, _ = cambios_entre(previo, actual, INTERVALO_SEG,
                                  ignorar=relojes_conocidos)
        estables = 0 if nuevos else estables + 1
        print(f"   ... {int(ahora() - t_enter)} s", flush=True)
    return actual, ahora(), cambios, primera


def informe(titulo, cantidad, cambios, primera, solos):
    L = [f"--- {titulo}: {cantidad} pagina(s)"]
    if not cambios:
        L.append("  Ningun contador de paginas cambio (descartados los relojes).")
        L.append("  Posibles causas: no se hicieron las paginas entre lecturas, o el equipo "
                 "no actualiza estos contadores por SNMP. Repite la fase.")
        return L
    # Un contador que ya cambiaba solo en el reposo no es confiable como candidato.
    exactos = [c for c in cambios if c[3] == cantidad and c[0] not in solos]
    otros = [c for c in cambios if c not in exactos]

    def linea(c):
        marca = "  [cambia solo en reposo]" if c[0] in solos else ""
        cuando = primera.get(c[0])
        tiempo = f"  (aparecio a los {int(cuando)} s)" if cuando is not None else ""
        return f"    {c[0]}: {c[1]} -> {c[2]}  (+{c[3]}){tiempo}{marca}"

    L.append(f"  Subieron EXACTAMENTE {cantidad} (candidatos):")
    L.extend([linea(c) for c in exactos] or ["    (ninguno)"])
    if otros:
        L.append("  Otros que tambien subieron (hojas, caras, totales, etc.):")
        L.extend(linea(c) for c in otros[:40])
    return L


async def principal(ip, con_color, entrada=input, dormir=asyncio.sleep, ahora=time.monotonic):
    fases = FASES_BN + (FASES_COLOR if con_color else [])
    raices, empresa = await raices_del_equipo(ip)
    print(f"Equipo {ip} | fabricante: {empresa or 'no identificado'}")
    salida = [f"PRUEBA DE CONTADORES {ip}  {datetime.now():%Y-%m-%d %H:%M}",
              f"fabricante (empresa): {empresa}", ""]

    base, t_base, solos, relojes = await reposo(ip, raices, dormir, ahora)
    if not base:
        sys.exit("No se obtuvieron contadores del equipo. Revisa IP y SNMP.")
    nota = (f"Reposo: {len(solos)} contador(es) cambiaron solos; "
            f"{len(relojes)} son relojes (se descartan).")
    print(nota)
    salida += [nota, ""]
    if solos:
        salida.append("  Contadores que cambian solos (alguien uso el equipo): "
                      + ", ".join(sorted(solos)))
        salida.append("")

    for titulo, cantidad, detalle in fases:
        entrada(f"\n>>> Haz ahora {cantidad} {detalle} ({titulo}).\n"
                "    Cuando el equipo TERMINE de imprimir, presiona Enter y espera "
                "(el script lee el equipo hasta 4 minutos)... ")
        base, t_base, cambios, primera = await fase(
            ip, raices, base, t_base, solos, relojes, cantidad, dormir, ahora)
        lineas = informe(titulo, cantidad, cambios, primera, solos)
        salida.extend(lineas + [""])
        print("\n".join(lineas))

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
