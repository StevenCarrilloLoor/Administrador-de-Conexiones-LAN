@echo off
rem ===================================================================
rem  Compila AdministradorLAN.exe (onefile) con PyInstaller.
rem  Genera DOS ejecutables en dist\:
rem    - AdministradorLAN-test.exe : windowed, sin elevacion (verificacion)
rem    - AdministradorLAN.exe       : windowed + requireAdministrator (entrega)
rem  Salida detallada en logs\build.log
rem  Requiere haber corrido setup.bat antes (entorno .venv con las deps de la app).
rem ===================================================================
setlocal
cd /d "%~dp0"
set "BUILD_EXIT=0"
if not exist logs mkdir logs
set "LOG=%~dp0logs\build.log"
echo ===================================================== > "%LOG%"
echo  Build AdministradorLAN  %date% %time%                >> "%LOG%"
echo ===================================================== >> "%LOG%"

if not exist ".venv\Scripts\activate.bat" (
  echo No existe .venv. Ejecuta primero setup.bat
  echo No existe .venv. Ejecuta primero setup.bat >> "%LOG%"
  set "BUILD_EXIT=1"
  goto :end
)
call ".venv\Scripts\activate.bat"

echo Instalando dependencias de empaquetado (PyInstaller, pystray, Pillow)...
python -m pip install -r requirements-build.txt >> "%LOG%" 2>&1
if errorlevel 1 (
  echo ERROR: no se pudieron instalar las dependencias de empaquetado. >> "%LOG%"
  set "BUILD_EXIT=1"
  goto :result
)

echo Limpiando compilaciones anteriores...
if exist build rmdir /s /q build
if not exist dist mkdir dist
if exist "dist\AdministradorLAN-test.exe" del /q "dist\AdministradorLAN-test.exe" >> "%LOG%" 2>&1
if exist "dist\AdministradorLAN.exe" del /q "dist\AdministradorLAN.exe" >> "%LOG%" 2>&1
rem No borrar dist\data ni dist\logs: contienen los datos persistentes del usuario.
if exist "dist\AdministradorLAN-test.exe" (
  echo ERROR: dist\AdministradorLAN-test.exe esta en uso y no se puede reemplazar. >> "%LOG%"
  set "BUILD_EXIT=1"
  goto :result
)
if exist "dist\AdministradorLAN.exe" (
  echo ERROR: dist\AdministradorLAN.exe esta en uso y no se puede reemplazar. Cierra la aplicacion desde la bandeja. >> "%LOG%"
  set "BUILD_EXIT=1"
  goto :result
)

echo [1/2] Compilando variante de prueba (windowed, sin elevacion)...
set ACL_BUILD_TEST=1
python -m PyInstaller --noconfirm --clean AdministradorLAN.spec >> "%LOG%" 2>&1
if errorlevel 1 (
  set ACL_BUILD_TEST=
  echo ERROR: fallo la compilacion de AdministradorLAN-test.exe. >> "%LOG%"
  set "BUILD_EXIT=1"
  goto :result
)
set ACL_BUILD_TEST=

echo [2/2] Compilando ejecutable final (windowed, requireAdministrator)...
python -m PyInstaller --noconfirm --clean AdministradorLAN.spec >> "%LOG%" 2>&1
if errorlevel 1 (
  echo ERROR: fallo la compilacion de AdministradorLAN.exe. >> "%LOG%"
  set "BUILD_EXIT=1"
  goto :result
)

:result
echo. >> "%LOG%"
echo --- Contenido de dist\ --- >> "%LOG%"
dir dist >> "%LOG%" 2>&1
if not exist "dist\AdministradorLAN-test.exe" set "BUILD_EXIT=1"
if not exist "dist\AdministradorLAN.exe" set "BUILD_EXIT=1"
if "%BUILD_EXIT%"=="0" echo RESULTADO: OK - ambos ejecutables fueron generados. >> "%LOG%"
if not "%BUILD_EXIT%"=="0" echo RESULTADO: ERROR - la compilacion no termino correctamente. Revisa el log. >> "%LOG%"

:end
type "%LOG%"
echo.
echo (Log completo en logs\build.log)
endlocal & exit /b %BUILD_EXIT%
