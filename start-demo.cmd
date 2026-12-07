@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not exist ".env" copy /y ".env.example" ".env" >nul || exit /b 1
if not exist ".venv\Scripts\python.exe" (
    uv sync --locked || exit /b 1
)
if not exist "frontend\dist\index.html" (
    call pnpm.cmd --dir frontend install --frozen-lockfile || exit /b 1
    call pnpm.cmd --dir frontend build || exit /b 1
)
set "PYTHONPATH=backend;."
set "WSLENV=PYTHONPATH:%WSLENV%"
echo Workbench: http://127.0.0.1:8782  -  Ctrl+C to stop.
wsl.exe --exec sh -c "docker compose up -d --wait postgres && exec ./.venv/Scripts/python.exe -X utf8 -m app.api"
exit /b %errorlevel%
