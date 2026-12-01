# -*- coding: utf-8 -*-
"""
Cambio v3 (requiere haber aplicado antes aplicar_cambios_v2.py):
  Fichas del dashboard reorganizadas por tipo de produccion de HOY:
    - COPIAS HOY:      total, y desglose B/N y color
    - IMPRESIONES HOY: total, y desglose B/N y color
  Ademas el endpoint devuelve copias_total e impresiones_total.

Uso, dentro de la carpeta PrinterMonitor_Limpio:
    python aplicar_cambios_v3.py
Es todo-o-nada y deja copia .bak de cada archivo modificado.
"""
import shutil
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent
CAMBIOS = {}

# ---------------------------------------------------------------- impresoras.py
CAMBIOS["app/routers/impresoras.py"] = [
    (
        '        "equipos_total": len(ids_impresoras),\n',
        '        "equipos_total": len(ids_impresoras),\n'
        '        "copias_total": (\n'
        '            produccion["copias_bn"] + produccion["copias_color"]\n'
        '            if produccion["copias_bn"] is not None\n'
        '            and produccion["copias_color"] is not None else None\n'
        '        ),\n'
        '        "impresiones_total": (\n'
        '            produccion["impresiones_bn"] + produccion["impresiones_color"]\n'
        '            if produccion["impresiones_bn"] is not None\n'
        '            and produccion["impresiones_color"] is not None else None\n'
        '        ),\n',
    ),
]

# ------------------------------------------------------------------- index.html
HTML_VIEJO = r''' <article class="resumen-card bn">
  <div class="stat-label">PRODUCCIÓN B/N HOY</div>
  <div class="stat-value" id="totalImpresionesBN">—</div>
  <div class="resumen-nota" id="detalleImpresionesBN">Impresiones: — · Copias: —</div>
 </article>
 <article class="resumen-card color">
  <div class="stat-label">PRODUCCIÓN COLOR HOY</div>
  <div class="stat-value" id="totalImpresionesColor">—</div>
  <div class="resumen-nota" id="detalleImpresionesColor">Impresiones: — · Copias: —</div>
 </article>
'''

HTML_NUEVO = r''' <article class="resumen-card">
  <div class="stat-label">COPIAS HOY</div>
  <div class="stat-value" id="totalCopias">—</div>
  <div class="resumen-nota" id="detalleCopias">B/N: — · Color: —</div>
 </article>
 <article class="resumen-card">
  <div class="stat-label">IMPRESIONES HOY</div>
  <div class="stat-value" id="totalImpresiones">—</div>
  <div class="resumen-nota" id="detalleImpresiones">B/N: — · Color: —</div>
 </article>
'''

JS_VIEJO = r''' // El total solo se calcula cuando el histórico entrega ambos componentes.
 // Nunca se reparte el contador general entre B/N y color ni se inventan ceros.
 const totalBN=bnImp!==null&&bnCop!==null?bnImp+bnCop:null;
 const totalColor=colorImp!==null&&colorCop!==null?colorImp+colorCop:null;

 $("totalImpresionesBN").textContent=totalBN===null?"—":formatoNumero(totalBN);
 $("totalImpresionesColor").textContent=totalColor===null?"—":formatoNumero(totalColor);

 // Solo algunos equipos exponen contadores B/N y color validados:
 // se muestra la cobertura para que la cifra no parezca el total de la flota.
 const cobertura=datos.equipos_total
  ?` · ${datos.equipos_con_desglose??0}/${datos.equipos_total} equipos`
  :"";
 $("detalleImpresionesBN").textContent=
  `Impresiones: ${bnImp===null?"—":formatoNumero(bnImp)} · Copias: ${bnCop===null?"—":formatoNumero(bnCop)}${cobertura}`;
 $("detalleImpresionesColor").textContent=
  `Impresiones: ${colorImp===null?"—":formatoNumero(colorImp)} · Copias: ${colorCop===null?"—":formatoNumero(colorCop)}${cobertura}`;

 if(datos.exito===false){
  $("detalleImpresionesBN").textContent="No se pudo consultar el historial diario.";
  $("detalleImpresionesColor").textContent="No se pudo consultar el historial diario.";
 }
'''

JS_NUEVO = r''' // El total solo se calcula cuando el histórico entrega ambos componentes
 // (B/N y color). Nunca se reparte el contador general ni se inventan ceros.
 const totalCopias=bnCop!==null&&colorCop!==null?bnCop+colorCop:null;
 const totalImpresiones=bnImp!==null&&colorImp!==null?bnImp+colorImp:null;
 const texto=v=>v===null?"—":formatoNumero(v);

 // Solo algunos equipos exponen contadores B/N y color validados:
 // se muestra la cobertura para que la cifra no parezca el total de la flota.
 const cobertura=datos.equipos_total
  ?` · ${datos.equipos_con_desglose??0}/${datos.equipos_total} equipos`
  :"";

 $("totalCopias").textContent=texto(totalCopias);
 $("detalleCopias").textContent=
  `B/N: ${texto(bnCop)} · Color: ${texto(colorCop)}${cobertura}`;
 $("totalImpresiones").textContent=texto(totalImpresiones);
 $("detalleImpresiones").textContent=
  `B/N: ${texto(bnImp)} · Color: ${texto(colorImp)}${cobertura}`;

 if(datos.exito===false){
  $("detalleCopias").textContent="No se pudo consultar el historial diario.";
  $("detalleImpresiones").textContent="No se pudo consultar el historial diario.";
 }
'''

CAMBIOS["static/index.html"] = [
    (HTML_VIEJO, HTML_NUEVO),
    (JS_VIEJO, JS_NUEVO),
]

YA_APLICADO = {
    "app/routers/impresoras.py": '"copias_total"',
    "static/index.html": 'id="totalCopias"',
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
                    f"{viejo[:120]!r}\n"
                    "Revisa que aplicar_cambios_v2.py ya se haya ejecutado. "
                    "No se modificó ningún archivo."
                )
            texto = texto.replace(viejo, nuevo, 1)

        if usa_crlf:
            texto = texto.replace("\n", "\r\n")
        nuevos[ruta] = texto

    for ruta, texto in nuevos.items():
        archivo = RAIZ / ruta
        shutil.copy2(archivo, str(archivo) + ".bak3")
        archivo.write_bytes(texto.encode("utf-8"))
        print(f"OK: {ruta}  (copia: {ruta}.bak3)")

    print("Listo. Reinicia el sistema y recarga el dashboard con Ctrl+F5.")


if __name__ == "__main__":
    main()