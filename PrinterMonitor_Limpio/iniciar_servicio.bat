@echo off
cd /d C:\PrinterMonitor_Limpio
powershell -NoProfile -Command "if (Get-NetTCPConnection -LocalPort 8080 -State Listen -ErrorAction SilentlyContinue) { exit 1 }"
if errorlevel 1 exit /b
if not exist logs mkdir logs
echo [%date% %time%] Servicio iniciado > logs\servicio.log
:inicio
echo [%date% %time%] Arrancando uvicorn >> logs\servicio.log
C:\PrinterMonitor\venv\Scripts\python.exe -u -m uvicorn main:app --host 0.0.0.0 --port 8080 --no-access-log >> logs\servicio.log 2>&1
echo [%date% %time%] uvicorn se detuvo (codigo %errorlevel%), reintento en 15 s >> logs\servicio.log
ping -n 16 127.0.0.1 > nul
goto inicio