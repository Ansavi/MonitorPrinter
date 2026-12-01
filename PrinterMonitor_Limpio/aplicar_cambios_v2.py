# -*- coding: utf-8 -*-
"""
Cambios para la version actual del repo (30-11), sin necesitar git:
  1. main.py: activa el router nuevo (impresoras.py) en lugar de printers.py
  2. impresoras.py: el dashboard ya no lanza consultas SNMP en cada carga;
     solo lee lo guardado. Agrega equipos_con_desglose / equipos_total.
  3. monitor_service.py: muestreo automatico de contadores de produccion
     (copias/impresiones B/N y color) cada 15 minutos.
  4. discovery_service.py: sonda PWG-Counter-MIB (solo recolecta).
  5. index.html: la ficha muestra cuantos equipos aportan datos (ej. 2/13).

Uso, dentro de la carpeta PrinterMonitor_Limpio:
    python aplicar_cambios_v2.py
Es todo-o-nada y deja copia .bak de cada archivo modificado.
"""
import shutil
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent
CAMBIOS = {}

# ------------------------------------------------------------------- main.py
CAMBIOS["main.py"] = [
    (
        "from app.routers.printers import router as printers_router\n",
        "from app.routers.impresoras import router as impresoras_router\n",
    ),
    (
        "app.include_router(printers_router)\n",
        "app.include_router(impresoras_router)\n",
    ),
]

# ------------------------------------------------------------- impresoras.py
CAMBIOS["app/routers/impresoras.py"] = [
    (
        "    # Captura una muestra por minuto en los fabricantes con OID de producción\n"
        "    # validados. Los errores individuales no bloquean el dashboard.\n",
        "    # El muestreo SNMP de producción lo hace el monitor en segundo plano\n"
        "    # (cada 15 min). Aquí solo se lee lo ya guardado: abrir el dashboard\n"
        "    # no genera tráfico SNMP.\n",
    ),
    (
        "    resultados_muestreo = await asyncio.gather(\n"
        "        *(registrar_contadores_produccion(printer_id) for printer_id in ids_impresoras),\n"
        "        return_exceptions=True,\n"
        "    )\n",
        "    resultados_muestreo = []\n",
    ),
    (
        '        "impresoras_consultadas_produccion": len(ids_impresoras),\n',
        '        "equipos_total": len(ids_impresoras),\n'
        '        "equipos_con_desglose": max(\n'
        '            produccion[f"{campo}_equipos"]\n'
        '            for campo in (\n'
        '                "impresiones_bn", "copias_bn",\n'
        '                "impresiones_color", "copias_color",\n'
        '            )\n'
        '        ),\n'
        '        "impresoras_consultadas_produccion": len(ids_impresoras),\n',
    ),
]

# --------------------------------------------------------- monitor_service.py
FUNC = r'''async def registrar_produccion_impresoras():
    """
    Muestrea los contadores de producción (B/N y color) en segundo plano.
    Antes solo se guardaban al abrir el dashboard, lo que dejaba huecos
    en el cálculo diario. Los equipos sin OID de producción validado se
    omiten solos (la función devuelve un motivo y no guarda nada).
    """
    with closing(get_connection()) as connection:
        ids = [
            fila["id"] for fila in connection.execute(
                "SELECT id FROM printers WHERE estado = 'ONLINE'"
            ).fetchall()
        ]

    semaforo = asyncio.Semaphore(MAX_CONCURRENTES)

    async def muestrear(printer_id):
        async with semaforo:
            try:
                return await registrar_contadores_produccion(printer_id)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                print(f"[PRODUCCION] Error en impresora {printer_id}: {error}")
                return None

    await asyncio.gather(*[muestrear(i) for i in ids])
    print(f"[PRODUCCION] Muestreo finalizado ({len(ids)} impresoras ONLINE).")


'''

CAMBIOS["app/services/monitor_service.py"] = [
    (
        "from app.services.discovery_service import descubrir_impresora\n",
        "from app.services.discovery_service import (\n"
        "    descubrir_impresora,\n"
        "    registrar_contadores_produccion,\n"
        ")\n",
    ),
    (
        "INTERVALO_CONTADORES = 300  # 5 minutos\n",
        "INTERVALO_CONTADORES = 300  # 5 minutos\n"
        "INTERVALO_PRODUCCION = 900  # 15 minutos: copias/impresiones B/N y color\n",
    ),
    (
        "async def descubrir_impresoras_vencidas():",
        FUNC + "async def descubrir_impresoras_vencidas():",
    ),
    (
        "    siguiente_lectura_contadores = 0\n\n    while True:",
        "    siguiente_lectura_contadores = 0\n"
        "    siguiente_lectura_produccion = 0\n\n    while True:",
    ),
    (
        "                siguiente_lectura_contadores = (\n"
        "                    asyncio.get_running_loop().time()\n"
        "                    + INTERVALO_CONTADORES\n"
        "                )\n",
        "                siguiente_lectura_contadores = (\n"
        "                    asyncio.get_running_loop().time()\n"
        "                    + INTERVALO_CONTADORES\n"
        "                )\n"
        "\n"
        "            if ahora >= siguiente_lectura_produccion:\n"
        "                await registrar_produccion_impresoras()\n"
        "\n"
        "                siguiente_lectura_produccion = (\n"
        "                    asyncio.get_running_loop().time()\n"
        "                    + INTERVALO_PRODUCCION\n"
        "                )\n",
    ),
]

# ---------------------------------------------------- discovery_service.py
CAMBIOS["app/services/discovery_service.py"] = [
    (
        '    {\n        "nombre": "IF-MIB",\n        "oid": "1.3.6.1.2.1.2.2.1",\n    },\n]',
        '    {\n        "nombre": "IF-MIB",\n        "oid": "1.3.6.1.2.1.2.2.1",\n    },\n'
        '    # SONDA: contadores estándar PWG (Imaging Counter MIB, PWG 5106.3).\n'
        '    # Distingue copia/impresión y monocromo/color sin depender de la marca,\n'
        '    # pero cada fabricante decide si lo implementa. Solo se recolecta;\n'
        '    # aún no se interpreta hasta validar qué equipos responden.\n'
        '    {\n        "nombre": "PWG-Counter-MIB",\n        "oid": "1.3.6.1.4.1.2699.1",\n    },\n]',
    ),
]

# ----------------------------------------------------------------- index.html
CAMBIOS["static/index.html"] = [
    (
        ' $("detalleImpresionesBN").textContent=\n'
        '  `Impresiones: ${bnImp===null?"—":formatoNumero(bnImp)} · Copias: ${bnCop===null?"—":formatoNumero(bnCop)}`;\n'
        ' $("detalleImpresionesColor").textContent=\n'
        '  `Impresiones: ${colorImp===null?"—":formatoNumero(colorImp)} · Copias: ${colorCop===null?"—":formatoNumero(colorCop)}`;',
        ' // Solo algunos equipos exponen contadores B/N y color validados:\n'
        ' // se muestra la cobertura para que la cifra no parezca el total de la flota.\n'
        ' const cobertura=datos.equipos_total\n'
        '  ?` · ${datos.equipos_con_desglose??0}/${datos.equipos_total} equipos`\n'
        '  :"";\n'
        ' $("detalleImpresionesBN").textContent=\n'
        '  `Impresiones: ${bnImp===null?"—":formatoNumero(bnImp)} · Copias: ${bnCop===null?"—":formatoNumero(bnCop)}${cobertura}`;\n'
        ' $("detalleImpresionesColor").textContent=\n'
        '  `Impresiones: ${colorImp===null?"—":formatoNumero(colorImp)} · Copias: ${colorCop===null?"—":formatoNumero(colorCop)}${cobertura}`;',
    ),
]

# Marca que indica que el archivo ya tiene el cambio
YA_APLICADO = {
    "main.py": "from app.routers.impresoras import router as impresoras_router",
    "app/routers/impresoras.py": '"equipos_con_desglose"',
    "app/services/monitor_service.py": "registrar_produccion_impresoras",
    "app/services/discovery_service.py": "PWG-Counter-MIB",
    "static/index.html": "const cobertura=datos.equipos_total",
}


def main():
    nuevos = {}
    for ruta, ediciones in CAMBIOS.items():
        archivo = RAIZ / ruta
        if not archivo.exists():
            sys.exit(f"ERROR: no existe {archivo}. Ejecuta el script dentro de PrinterMonitor_Limpio.")

        crudo = archivo.read_bytes().decode("utf-8")
        usa_crlf = "\r\n" in crudo
        texto = crudo.replace("\r\n", "\n")

        if YA_APLICADO[ruta] in texto:
            print(f"OMITIDO (ya aplicado): {ruta}")
            continue

        for viejo, nuevo in ediciones:
            repeticiones = texto.count(viejo)
            if repeticiones != 1:
                sys.exit(
                    f"ERROR en {ruta}: se esperaba 1 coincidencia y hay {repeticiones} para:\n"
                    f"{viejo[:120]!r}\nNo se modificó ningún archivo."
                )
            texto = texto.replace(viejo, nuevo, 1)

        if usa_crlf:
            texto = texto.replace("\n", "\r\n")
        nuevos[ruta] = texto

    for ruta, texto in nuevos.items():
        archivo = RAIZ / ruta
        shutil.copy2(archivo, str(archivo) + ".bak")
        archivo.write_bytes(texto.encode("utf-8"))
        print(f"OK: {ruta}  (copia: {ruta}.bak)")

    print("Listo. Reinicia el sistema.")


if __name__ == "__main__":
    main()
