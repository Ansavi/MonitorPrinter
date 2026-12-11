import asyncio
from contextlib import suppress
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse

from app.database import init_db
from app.routers.impresoras import router as impresoras_router
from app.routers.scanner import router as scanner_router
from app.services.monitor_service import ejecutar_monitoreo, tarea_corte_medianoche


BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
INDEX_FILE = STATIC_DIR / "index.html"
PRINTERS_FILE = STATIC_DIR / "impresoras.html"


app = FastAPI(
    title="Printer Monitor",
    description="Sistema centralizado de monitoreo de impresoras",
    version="1.0.0"
)


@app.on_event("startup")
async def iniciar_sistema():
    init_db()

    app.state.monitor_task = asyncio.create_task(
        ejecutar_monitoreo()
    )
    app.state.corte_task = asyncio.create_task(tarea_corte_medianoche())


@app.on_event("shutdown")
async def detener_sistema():
    corte = getattr(app.state, "corte_task", None)
    if corte:
        corte.cancel()
        with suppress(asyncio.CancelledError):
            await corte

    tarea = getattr(app.state, "monitor_task", None)

    if tarea:
        tarea.cancel()

        with suppress(asyncio.CancelledError):
            await tarea


app.include_router(impresoras_router)
app.include_router(scanner_router)


@app.get("/", include_in_schema=False)
def inicio():
    return FileResponse(INDEX_FILE)


@app.get("/impresoras", include_in_schema=False)
def gestion_impresoras():
    return FileResponse(PRINTERS_FILE)


@app.get("/suministros", include_in_schema=False)
def suministros():
    return FileResponse(INDEX_FILE)


@app.get("/api/estado")
def estado():
    return {
        "sistema": "Printer Monitor",
        "estado": "OPERATIVO",
        "version": "1.0.0",
        "mensaje": "Servidor iniciado correctamente"
    }