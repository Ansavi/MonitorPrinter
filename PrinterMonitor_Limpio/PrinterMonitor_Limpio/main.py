import asyncio
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse

from app.database import init_db
from app.routers.impresoras import router as impresoras_router
from app.routers.scanner import router as scanner_router
from app.services.monitor_service import ejecutar_monitoreo


BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
INDEX_FILE = STATIC_DIR / "index.html"
PRINTERS_FILE = STATIC_DIR / "impresoras.html"


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()

    tarea = asyncio.create_task(ejecutar_monitoreo())
    app.state.monitor_task = tarea

    yield

    tarea.cancel()

    with suppress(asyncio.CancelledError):
        await tarea


app = FastAPI(
    title="Printer Monitor",
    description="Sistema centralizado de monitoreo de impresoras",
    version="1.1.0",
    lifespan=lifespan,
)

app.include_router(impresoras_router)
app.include_router(scanner_router)


@app.get("/", include_in_schema=False)
def inicio():
    return FileResponse(INDEX_FILE)


@app.get("/impresoras", include_in_schema=False)
def gestion_impresoras():
    return FileResponse(PRINTERS_FILE)


@app.get("/api/estado")
def estado():
    return {
        "sistema": "Printer Monitor",
        "estado": "OPERATIVO",
        "version": "1.1.0",
        "mensaje": "Servidor iniciado correctamente",
    }
