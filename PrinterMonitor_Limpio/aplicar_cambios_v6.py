# -*- coding: utf-8 -*-
"""
Paso 3: el dashboard muestra la antiguedad de los datos.

Requiere aplicar_cambios_v5.py (el dashboard lee de la BD).
Solo modifica static/index.html:
  - Cada impresora muestra "Actualizado hace X min"; en ambar si la lectura
    esta desactualizada (contadores > 15 min o suministros > 25 min).
  - Aviso superior cuando el monitoreo no esta actualizando datos
    (todos los equipos desactualizados) o cuando solo algunos lo estan.
  - Alerta "Datos desactualizados" por equipo (si no son todos).
  - La ficha del equipo muestra la hora de la ultima lectura guardada.
  - El tiempo transcurrido se actualiza solo cada 30 s, sin consultar nada.
  - El dashboard se refresca cada 60 s (antes 5 min): ahora solo lee la BD.

Uso, dentro de la carpeta PrinterMonitor_Limpio:
    python aplicar_cambios_v6.py
Es todo-o-nada y deja copia .bak6 del archivo modificado.
"""
import shutil
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent

CSS = r'''.edad{color:var(--gris);font-size:12px;margin-top:3px}
.edad.vieja{display:inline-block;color:#99600b;background:#fff3d9;border-radius:6px;padding:2px 7px;font-weight:600}
.aviso-monitor{display:none;margin:0 0 18px;padding:12px 16px;border-radius:8px;background:#fff3d9;border:1px solid var(--naranja);color:#7a4d06;font-size:15px;font-weight:600}
'''

JS = r'''/* ANTIGÜEDAD DE LOS DATOS (lecturas guardadas por el monitor) */

function textoEdad(segundos){
 if(segundos===null||segundos===undefined)return"sin lectura";
 if(segundos<60)return"hace menos de 1 min";
 const min=Math.floor(segundos/60);
 if(min<60)return`hace ${min} min`;
 const h=Math.floor(min/60),m=min%60;
 if(h<24)return m?`hace ${h} h ${m} min`:`hace ${h} h`;
 const d=Math.floor(h/24);
 return`hace ${d} ${d===1?"día":"días"}`;
}

// La edad se calcula con la hora de captura (observado_en) para que siga
// avanzando entre consultas sin pedir nada al servidor.
function calcularEdad(obsContadores,obsSuministros){
 const ahora=Date.now();
 const seg=valor=>{
  const t=valor?new Date(valor).getTime():NaN;
  return Number.isNaN(t)?null:Math.max(0,Math.round((ahora-t)/1000));
 };
 const ec=seg(obsContadores),es=seg(obsSuministros);
 return{
  segundos:ec,
  vieja:ec===null||ec>UMBRAL_CONTADORES_SEG||(es!==null&&es>UMBRAL_SUMINISTROS_SEG)
 };
}

// Devuelve null cuando los datos vienen de una consulta en vivo (sin edad).
function edadEquipo(e){
 const c=e.contadores||{},s=e.suministros||{};
 if(c.fuente!=="BD"&&s.fuente!=="BD")return null;
 return calcularEdad(c.observado_en,s.observado_en);
}

function textoEstadoEdad(edad){
 if(edad.segundos===null)return"⚠ Sin lecturas guardadas";
 return`${edad.vieja?"⚠ ":""}Actualizado ${textoEdad(edad.segundos)}`;
}

function htmlEdad(e){
 const edad=edadEquipo(e);
 if(!edad)return"";
 const c=e.contadores||{},s=e.suministros||{};
 return`<div class="edad${edad.vieja?" vieja":""}" data-oc="${escapar(c.observado_en||"")}" data-os="${escapar(s.observado_en||"")}">${textoEstadoEdad(edad)}</div>`;
}

function refrescarEdades(){
 document.querySelectorAll(".edad[data-oc]").forEach(el=>{
  const edad=calcularEdad(el.dataset.oc,el.dataset.os);
  el.classList.toggle("vieja",edad.vieja);
  el.textContent=textoEstadoEdad(edad);
 });
}

function actualizarAvisoMonitor(){
 const aviso=$("avisoMonitor");
 if(!aviso)return;

 const edades=ultimosResultados.map(edadEquipo).filter(Boolean);
 const viejas=edades.filter(x=>x.vieja);

 if(!edades.length||!viejas.length){
  aviso.style.display="none";
  return;
 }

 if(viejas.length===edades.length){
  const recientes=edades.map(x=>x.segundos).filter(x=>x!==null);
  const detalle=recientes.length
   ?`La lectura más reciente fue ${textoEdad(Math.min(...recientes))}.`
   :"Aún no hay lecturas guardadas.";
  aviso.textContent=`⚠ El monitoreo no está actualizando datos. ${detalle} Se muestran los últimos valores guardados; revisa que el servicio esté en ejecución.`;
 }else{
  aviso.textContent=`⚠ ${viejas.length} de ${edades.length} equipos tienen datos desactualizados.`;
 }

 aviso.style.display="block";
}

function textoLecturaFicha(x){
 if(!x||x.fuente!=="BD")return"Consulta en vivo";
 const t=x.observado_en?new Date(x.observado_en):null;
 if(!t||Number.isNaN(t.getTime()))return"Sin lecturas guardadas";
 const seg=Math.max(0,Math.round((Date.now()-t.getTime())/1000));
 return`${textoEdad(seg)} (${t.toLocaleString("es-PE")})`;
}

'''

FILA = 'function crearFilaInventario(e,columnasContador,columnasSuministro){'

CAMBIOS = {
    "static/index.html": [
        # estilos
        (
            ".muted{color:var(--gris);font-size:13px;margin-top:4px}\n",
            ".muted{color:var(--gris);font-size:13px;margin-top:4px}\n" + CSS,
        ),
        # aviso superior
        (
            '<div class="error-box" id="errorGeneral"></div>\n',
            '<div class="error-box" id="errorGeneral"></div>\n'
            '<div class="aviso-monitor" id="avisoMonitor" role="alert"></div>\n',
        ),
        # constantes y refresco: ahora solo se lee la BD
        (
            "const INTERVALO_ACTUALIZACION=5*60*1000;\n",
            "const INTERVALO_ACTUALIZACION=60*1000; // lee la BD, no consulta SNMP\n"
            "const UMBRAL_CONTADORES_SEG=15*60;  // el monitor lee contadores cada 5 min\n"
            "const UMBRAL_SUMINISTROS_SEG=25*60; // y suministros cada 10 min\n",
        ),
        # funciones nuevas
        (FILA, JS + FILA),
        # edad en cada fila
        (
            '   <div class="muted">${estadoVisual(estado)}</div>\n',
            '   <div class="muted">${estadoVisual(estado)}</div>\n'
            '   ${htmlEdad(e)}\n',
        ),
        # alertas por equipo
        (
            "function calcularAlertas(equipos=ultimosResultados){\n const lista=[];\n",
            "function calcularAlertas(equipos=ultimosResultados){\n const lista=[];\n"
            " // Si TODOS estan desactualizados el aviso superior lo explica;\n"
            " // no se genera una alerta por cada equipo.\n"
            " const todosViejos=ultimosResultados.length>0&&ultimosResultados.every(x=>edadEquipo(x)?.vieja);\n",
        ),
        (
            '  if(clasificarResultado(e.contadores)==="OFFLINE"){\n'
            '   lista.push({sev:"crit",id:i.id,nombre:i.nombre,texto:"Sin respuesta SNMP"});\n'
            '  }\n',
            '  if(clasificarResultado(e.contadores)==="OFFLINE"){\n'
            '   lista.push({sev:"crit",id:i.id,nombre:i.nombre,texto:"Sin respuesta SNMP"});\n'
            '  }else{\n'
            '   const edad=edadEquipo(e);\n'
            '   if(edad?.vieja&&!todosViejos){\n'
            '    lista.push({sev:"warn",id:i.id,nombre:i.nombre,texto:edad.segundos===null?"Sin lecturas guardadas":`Datos desactualizados · última lectura ${textoEdad(edad.segundos)}`});\n'
            '   }\n'
            '  }\n',
        ),
        # aviso al renderizar
        (
            " actualizarClasificacion();\n actualizarResumen();\n renderizarAlertasPorSede();\n",
            " actualizarClasificacion();\n actualizarResumen();\n renderizarAlertasPorSede();\n"
            " actualizarAvisoMonitor();\n",
        ),
        # ficha del equipo
        (
            '  crearDatoFicha("Clasificación",tipo)\n ].join("");',
            '  crearDatoFicha("Clasificación",tipo),\n'
            '  crearDatoFicha("Contadores actualizados",textoLecturaFicha(cont)),\n'
            '  crearDatoFicha("Suministros actualizados",textoLecturaFicha(suministros))\n'
            ' ].join("");',
        ),
        # el tiempo transcurrido avanza solo
        (
            " window.setInterval(actualizarCuentaRegresiva,1000);\n",
            " window.setInterval(actualizarCuentaRegresiva,1000);\n"
            " window.setInterval(()=>{refrescarEdades();actualizarAvisoMonitor();renderizarAlertasPorSede();},30000);\n",
        ),
    ],
}

YA_APLICADO = {"static/index.html": "function calcularEdad("}


def main():
    router = RAIZ / "app/routers/impresoras.py"
    if (not router.exists()
            or "def leer_contadores_desde_bd" not in router.read_text(encoding="utf-8")):
        sys.exit(
            "ERROR: primero aplica aplicar_cambios_v5.py (el dashboard debe leer de la BD). "
            "No se modificó ningún archivo."
        )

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
        shutil.copy2(archivo, str(archivo) + ".bak6")
        archivo.write_bytes(texto.encode("utf-8"))
        print(f"OK: {ruta}  (copia: {ruta}.bak6)")

    print("Listo. Recarga el dashboard con Ctrl+F5.")


if __name__ == "__main__":
    main()
