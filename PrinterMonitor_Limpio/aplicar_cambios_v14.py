# -*- coding: utf-8 -*-
"""
Perfil de la HP LaserJet Pro M501 (solo impresion) + requisito por modelo.

Requiere aplicar_cambios_v9.py (servicio de perfiles).

Que hace:
  1. perfiles_service.py:
       - Nuevo requisito de perfil "descripcion_contiene": el perfil solo se
         aplica si el modelo del equipo (hrDeviceDescr/sysDescr) contiene alguna
         de las palabras indicadas. Asi un perfil validado en un modelo no se
         aplica por error a otros modelos de la misma marca.
       - Un perfil con requisitos que este sistema no conoce se IGNORA (antes se
         aplicaba sin ese requisito): evita perfiles aplicados a medias.
  2. data/perfiles_contadores.json: agrega el perfil
     "HP LaserJet Pro M501 (solo impresion)" si no existe. Valida contra el
     panel de 10.65.170.180: el contador estandar coincide con el panel
     (+0,0 %). Es un equipo monocromo sin copia: todo son impresiones B/N.

Uso, con el sistema DETENIDO, dentro de PrinterMonitor_Limpio:
    python aplicar_cambios_v14.py
Es todo-o-nada y deja copias .bak14 de los archivos que modifica.
"""
import json
import shutil
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent

FUNCION_DESCRIPCION = r'''REQUISITOS_CONOCIDOS = {"colorantes_max", "descripcion_contiene"}
OID_SYS_DESCR = "1.3.6.1.2.1.1.1"
OID_HR_DEVICE_DESCR = "1.3.6.1.2.1.25.3.2.1.3"


async def descripcion_del_equipo(ip):
    """Modelo del equipo (hrDeviceDescr + sysDescr) en minusculas; None si no responde."""
    partes = []
    respondio = False
    for oid in (OID_HR_DEVICE_DESCR, OID_SYS_DESCR):
        resultado = await snmp_walk(ip, oid)
        if resultado.get("exito"):
            respondio = True
            partes.extend(str(d["valor"]) for d in (resultado.get("datos") or []))
    return " ".join(partes).lower() if respondio else None


'''

CAMBIOS = {
    "app/services/perfiles_service.py": [
        (
            "async def detectar_perfil(ip, perfiles):",
            FUNCION_DESCRIPCION + "async def detectar_perfil(ip, perfiles):",
        ),
        (
            "    for perfil in perfiles:\n"
            '        estado, _ = await sondear(ip, perfil["detectar"])\n',
            "    for perfil in perfiles:\n"
            '        requisitos = perfil.get("requisitos") or {}\n'
            "        desconocidos = set(requisitos) - REQUISITOS_CONOCIDOS\n"
            "        if desconocidos:\n"
            "            print(\n"
            '                f"[PERFILES] Perfil \'{perfil.get(\'nombre\')}\' ignorado: "\n'
            '                f"requisito(s) no soportado(s) {sorted(desconocidos)}."\n'
            "            )\n"
            "            continue\n\n"
            '        estado, _ = await sondear(ip, perfil["detectar"])\n',
        ),
        (
            "            if cantidad > maximo:\n"
            "                continue\n\n"
            "        return perfil, True\n",
            "            if cantidad > maximo:\n"
            "                continue\n\n"
            '        palabras = requisitos.get("descripcion_contiene")\n'
            "        if palabras:\n"
            "            descripcion = await descripcion_del_equipo(ip)\n"
            "            if descripcion is None:\n"
            "                definitivo = False\n"
            "                continue\n"
            "            if not any(str(p).lower() in descripcion for p in palabras):\n"
            "                continue\n\n"
            "        return perfil, True\n",
        ),
    ],
}

YA_APLICADO = {"app/services/perfiles_service.py": "descripcion_del_equipo"}

PERFIL_HP = {
    "nombre": "HP LaserJet Pro M501 (solo impresión)",
    "validado_con": (
        "Contraste contra el panel del 14-12-2026 en 10.65.170.180 (M501dn): el contador "
        "estándar coincide con el panel (+0,0 %). Equipo monocromo que no copia: todo lo "
        "que cuenta son impresiones B/N."
    ),
    "detectar": "1.3.6.1.2.1.43.10.2.1.4.1.1",
    "requisitos": {"colorantes_max": 1, "descripcion_contiene": ["M501"]},
    "contador_general": "1.3.6.1.2.1.43.10.2.1.4.1.1",
    "produccion": {"impresiones_bn": ["1.3.6.1.2.1.43.10.2.1.4.1.1"]},
}


def main():
    servicio = RAIZ / "app/services/perfiles_service.py"
    if not servicio.exists():
        sys.exit("ERROR: no existe perfiles_service.py. Primero aplica aplicar_cambios_v9.py.")

    nuevos = {}
    for ruta, ediciones in CAMBIOS.items():
        archivo = RAIZ / ruta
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

    # perfiles: se agrega el de HP sin tocar los existentes
    ruta_json = RAIZ / "data" / "perfiles_contadores.json"
    json_nuevo = None
    if ruta_json.exists():
        try:
            datos = json.loads(ruta_json.read_text(encoding="utf-8-sig"))
        except ValueError as error:
            sys.exit(f"ERROR: perfiles_contadores.json no es un JSON valido ({error}). No se modificó nada.")
        nombres = [p.get("nombre") for p in datos.get("perfiles", [])]
        if PERFIL_HP["nombre"] in nombres:
            print("OMITIDO (ya existe el perfil de HP): data/perfiles_contadores.json")
        else:
            datos.setdefault("perfiles", []).append(PERFIL_HP)
            json_nuevo = json.dumps(datos, ensure_ascii=False, indent=2) + "\n"
    else:
        print("AVISO: no existe data/perfiles_contadores.json; aplica v9 y vuelve a ejecutar.")

    for ruta, texto in nuevos.items():
        archivo = RAIZ / ruta
        shutil.copy2(archivo, str(archivo) + ".bak14")
        archivo.write_bytes(texto.encode("utf-8"))
        print(f"OK: {ruta}  (copia: {ruta}.bak14)")

    if json_nuevo is not None:
        shutil.copy2(ruta_json, str(ruta_json) + ".bak14")
        ruta_json.write_text(json_nuevo, encoding="utf-8")
        print("OK: data/perfiles_contadores.json (perfil de HP agregado)")

    print("Listo. Inicia el sistema.")


if __name__ == "__main__":
    main()
