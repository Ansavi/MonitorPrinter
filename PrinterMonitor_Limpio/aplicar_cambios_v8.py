# -*- coding: utf-8 -*-
"""
Suministros: toner reconocido aunque su nombre sea un codigo (TK-6727,
TK-3432S...). Corrige los equipos Kyocera que no mostraban el estado del
toner (10.65.170.248, .107, .95).

Reglas, aplicadas por impresora en el dashboard (static/index.html):
  1. Si el equipo reporta 2 suministros y uno es el toner residual (waste),
     el otro se asume TONER si tiene porcentaje, sin importar como se llame
     (black, toner, cartucho, un codigo de cartucho...).
  2. Si el equipo tiene un unico toner y su color no se puede deducir del
     nombre, se asume NEGRO (equipo monocromo).
Lo asumido se marca con "Asumido" en el detalle del suministro. Si el equipo
no informa porcentaje, no se asume nada: queda "Sin dato".

Uso, dentro de la carpeta PrinterMonitor_Limpio:
    python aplicar_cambios_v8.py
Es todo-o-nada y deja copia .bak8 del archivo modificado.
"""
import shutil
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent

HELPER = r'''/* INFERENCIA DE SUMINISTROS (toner aunque no se llame "toner") */

// Marcas internas (no se envian ni se mezclan con el texto del suministro).
const ROL_INFERIDO=Symbol("rolInferido");
const COLOR_INFERIDO=Symbol("colorInferido");
const ASUMIDO=Symbol("asumido");

function esResidualSuministro(s){
 const texto=textoCompletoObjeto(s);
 const tipo=normalizarTexto(s?.tipo_consumible||"");
 return[4,8,14].includes(Number(s?.tipo_snmp))||
  Number(s?.clase)===4||
  tipo.includes("residual")||
  /residual|waste|usado|used toner|desecho|recolector/.test(texto);
}

function inferirRolesSuministros(resultado){
 const lista=resultado?.suministros;
 if(!Array.isArray(lista)||!lista.length)return;

 // Regla 1: 2 suministros, uno residual. El otro es el toner si tiene porcentaje.
 const residuales=lista.filter(esResidualSuministro);
 if(lista.length===2&&residuales.length===1){
  const otro=lista.find(s=>!residuales.includes(s));
  if(otro&&porcentajeValido(otro.porcentaje)!==null&&clasificarRegistroSuministro(otro)!=="TONER"){
   otro[ROL_INFERIDO]="TONER";
   otro[ASUMIDO]=true;
  }
 }

 // Regla 2: un unico toner sin color reconocible -> negro (equipo monocromo).
 const toners=lista.filter(s=>clasificarRegistroSuministro(s)==="TONER");
 if(toners.length===1&&!identificarColorToner(toners[0])){
  toners[0][COLOR_INFERIDO]="Black";
  toners[0][ASUMIDO]=true;
 }
}

'''

CAMBIOS = {
    "static/index.html": [
        # funciones nuevas, antes de la clasificacion
        (
            "function clasificarRegistroSuministro(s){\n const texto=textoCompletoObjeto(s);\n",
            HELPER
            + "function clasificarRegistroSuministro(s){\n"
            " if(s&&s[ROL_INFERIDO])return s[ROL_INFERIDO];\n"
            " const texto=textoCompletoObjeto(s);\n",
        ),
        (
            "function identificarColorToner(s){\n const texto=textoCompletoObjeto(s);\n",
            "function identificarColorToner(s){\n"
            " if(s&&s[COLOR_INFERIDO])return s[COLOR_INFERIDO];\n"
            " const texto=textoCompletoObjeto(s);\n",
        ),
        # se aplica al cargar los suministros de cada equipo
        (
            " const c=await consultarEndpoint(`/api/impresoras/${encodeURIComponent(i.id)}/suministros`);\n"
            " return c.suministros||c;\n",
            " const c=await consultarEndpoint(`/api/impresoras/${encodeURIComponent(i.id)}/suministros`);\n"
            " const resultado=c.suministros||c;\n"
            " inferirRolesSuministros(resultado);\n"
            " return resultado;\n",
        ),
        # transparencia: se indica cuando el dato es asumido
        (
            ' if(ocup)detalle.push("Ocupación");\n',
            ' if(ocup)detalle.push("Ocupación");\n'
            ' if(s[ASUMIDO])detalle.push("Asumido");\n',
        ),
    ],
}

YA_APLICADO = {"static/index.html": "function inferirRolesSuministros("}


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
        shutil.copy2(archivo, str(archivo) + ".bak8")
        archivo.write_bytes(texto.encode("utf-8"))
        print(f"OK: {ruta}  (copia: {ruta}.bak8)")

    print("Listo. Recarga el dashboard con Ctrl+F5.")


if __name__ == "__main__":
    main()
