# -*- coding: utf-8 -*-
"""
Produccion de hoy POR IMPRESORA (para las columnas Copias/Impresiones B/N y
color del nuevo inventario del dashboard).

El endpoint /api/impresoras/historial/impresiones-hoy ahora devuelve ademas
"por_equipo": {"<id de impresora>": {"copias_bn":..., "impresiones_bn":...,
"copias_color":..., "impresiones_color":...}}, calculado con las mismas
lecturas y reglas que los totales.

Uso, dentro de la carpeta PrinterMonitor_Limpio:
    python aplicar_cambios_v10.py
Es todo-o-nada y deja copia .bak10 del archivo modificado.
"""
import shutil
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent

CAMBIOS = {
    "app/routers/impresoras.py": [
        (
            "    cobertura = {value: True for value in metricas.values()}\n",
            "    cobertura = {value: True for value in metricas.values()}\n"
            "    por_equipo = {}\n",
        ),
        (
            '        acumulados[salida] += diferencia["impresiones"]\n',
            '        acumulados[salida] += diferencia["impresiones"]\n'
            '        fila_equipo = por_equipo.setdefault(historial[-1]["printer_id"], {})\n'
            '        fila_equipo[salida] = fila_equipo.get(salida, 0) + diferencia["impresiones"]\n',
        ),
        (
            '    resultado["produccion_bn"] = {\n',
            '    resultado["por_equipo"] = {\n'
            '        str(printer_id): valores for printer_id, valores in por_equipo.items()\n'
            '    }\n'
            '    resultado["produccion_bn"] = {\n',
        ),
        (
            '        "produccion_bn": produccion["produccion_bn"],\n',
            '        "produccion_bn": produccion["produccion_bn"],\n'
            '        "por_equipo": produccion.get("por_equipo", {}),\n',
        ),
        (
            'if k not in ("produccion_bn", "produccion_color")},',
            'if k not in ("produccion_bn", "produccion_color", "por_equipo")},',
        ),
    ],
}

YA_APLICADO = {"app/routers/impresoras.py": '"por_equipo": produccion.get('}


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
        shutil.copy2(archivo, str(archivo) + ".bak10")
        archivo.write_bytes(texto.encode("utf-8"))
        print(f"OK: {ruta}  (copia: {ruta}.bak10)")

    print("Listo. Reinicia el sistema (detener e iniciar de nuevo).")


if __name__ == "__main__":
    main()
