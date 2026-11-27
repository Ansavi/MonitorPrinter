"""Corrige texto UTF-8 que fue leido como Latin-1 (mojibake).
Uso: python corregir_mojibake.py ruta/al/archivo.html
"""
import sys
from pathlib import Path

MAPA = [
    ("â€”", "—"), ("â†©", "↩"), ("â€œ", "“"), ("â€", "”"),
    ("Ã³", "ó"), ("Ã­", "í"), ("Ã¡", "á"), ("Ã©", "é"),
    ("Ãº", "ú"), ("Ã±", "ñ"),
    ("Ã“", "Ó"), ("Ãš", "Ú"), ("Ã‘", "Ñ"), ("Ã‰", "É"),
    ("Ã\x8d", "Í"), ("Ã\x81", "Á"),
    ("Â¿", "¿"), ("Â¡", "¡"), ("Â°", "°"), ("Â", ""),
]

def corregir(texto):
    for malo, bueno in MAPA:
        texto = texto.replace(malo, bueno)
    return texto

if __name__ == "__main__":
    ruta = Path(sys.argv[1])
    original = ruta.read_text(encoding="utf-8")
    ruta.write_text(corregir(original), encoding="utf-8")
    print(f"Corregido: {ruta}")
