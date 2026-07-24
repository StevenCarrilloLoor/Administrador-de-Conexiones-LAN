@echo off
setlocal
cd /d "%~dp0.."
set LOG=_ia\01_restore_point.log
> "%LOG%" echo === PUNTO DE RESTAURACION ===
if exist ".git\index.lock" del /f /q ".git\index.lock" >> "%LOG%" 2>&1
echo --- git add -A --- >> "%LOG%"
git add -A >> "%LOG%" 2>&1
echo --- git commit --- >> "%LOG%"
git commit -m "chore: punto de restauracion antes de la auditoria integral (Fase 3 en curso)" >> "%LOG%" 2>&1
echo --- git log --- >> "%LOG%"
git log --oneline -5 >> "%LOG%" 2>&1
echo --- git status --- >> "%LOG%"
git status --porcelain >> "%LOG%" 2>&1
echo ===FIN_OK=== >> "%LOG%"
endlocal
