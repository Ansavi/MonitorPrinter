
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator

from app.services.scanner_service import escanear_rango


router = APIRouter(
    prefix="/api/scanner",
    tags=["Escáner SNMP"]
)


class ScanRequest(BaseModel):
    ip_inicial: str = Field(..., min_length=7, max_length=15)
    ip_final: str = Field(..., min_length=7, max_length=15)

    @field_validator("ip_inicial", "ip_final")
    @classmethod
    def validar_ip(cls, valor):
        import ipaddress

        try:
            ip = ipaddress.ip_address(valor.strip())

            if ip.version != 4:
                raise ValueError("Solo se permiten direcciones IPv4.")

            return str(ip)

        except ValueError:
            raise ValueError("La dirección IP no es válida.")


@router.post("/escanear")
async def escanear(request: ScanRequest):
    resultado = await escanear_rango(
        request.ip_inicial,
        request.ip_final
    )

    if not resultado.get("exito"):
        raise HTTPException(
            status_code=400,
            detail=resultado.get("error", "No se pudo ejecutar el escaneo.")
        )

    return resultado
