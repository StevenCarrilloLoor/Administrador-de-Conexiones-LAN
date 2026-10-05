@echo off
rem ===================================================================
rem  Compila AdministradorLAN.exe (onefile) con PyInstaller.
rem  Genera DOS ejecutables en dist\:
rem    - AdministradorLAN-test.exe : windowed, sin elevacion (verificacion)
rem    - AdministradorLAN.exe       : windowed + requireAdministrator (entrega)
rem  y PRUEBA el de verificacion (autotest) antes de dar el resultado por bueno:
rem  que existan los dos .exe no demuestra que arranquen.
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

echo [1/3] Compilando variante de prueba (windowed, sin elevacion)...
set ACL_BUILD_TEST=1
python -m PyInstaller --noconfirm --clean AdministradorLAN.spec >> "%LOG%" 2>&1
if errorlevel 1 (
  set ACL_BUILD_TEST=
  echo ERROR: fallo la compilacion de AdministradorLAN-test.exe. >> "%LOG%"
  set "BUILD_EXIT=1"
  goto :result
)
set ACL_BUILD_TEST=

echo [2/3] Compilando ejecutable final (windowed, requireAdministrator)...
python -m PyInstaller --noconfirm --clean AdministradorLAN.spec >> "%LOG%" 2>&1
if errorlevel 1 (
  echo ERROR: fallo la compilacion de AdministradorLAN.exe. >> "%LOG%"
  set "BUILD_EXIT=1"
  goto :result
)

if not exist "dist\AdministradorLAN-test.exe" goto :result
if not exist "dist\AdministradorLAN.exe" goto :result
echo [3/3] Probando el ejecutable recien compilado (autotest, hasta 1 minuto)...
call :run_selftest
if errorlevel 1 set "BUILD_EXIT=1"

:result
echo. >> "%LOG%"
echo --- Contenido de dist\ --- >> "%LOG%"
dir dist >> "%LOG%" 2>&1
if not exist "dist\AdministradorLAN-test.exe" set "BUILD_EXIT=1"
if not exist "dist\AdministradorLAN.exe" set "BUILD_EXIT=1"
if "%BUILD_EXIT%"=="0" echo RESULTADO: OK - ambos ejecutables fueron generados y el autotest paso. >> "%LOG%"
if not "%BUILD_EXIT%"=="0" echo RESULTADO: ERROR - la compilacion o el autotest no terminaron correctamente. Revisa el log. >> "%LOG%"

:end
type "%LOG%"
echo.
echo (Log completo en logs\build.log)
endlocal & exit /b %BUILD_EXIT%


rem ===================================================================
rem  :run_selftest  -  arranca de verdad el ejecutable de prueba.
rem
rem  Ejecuta "AdministradorLAN-test.exe --selftest" (sin elevacion, sin
rem  dialogos, sin navegador ni bandeja): levanta el servidor en 127.0.0.1
rem  en un puerto libre, con el escaneo automatico apagado, consulta
rem  /api/auth/status y sale con 0 si respondio. Devuelve 1 si algo falla.
rem
rem  Se prueba una COPIA en una carpeta temporal nueva, no dist\ en si:
rem   - dist\ puede contener los datos reales (dist\data, dist\config.ini).
rem     El autotest lee el config.ini que tenga al lado, y sus redes
rem     enrutadas no se pueden anular desde aqui: cmd no sabe definir una
rem     variable vacia (set "LANMGR_ROUTED_SUBNETS=" la BORRA y volveria a
rem     valer el archivo). Sin config.ini al lado no hay nada que anular.
rem   - selftest_result.txt, console.log y launcher.log se escriben SIEMPRE
rem     en logs\ junto al .exe, se cambie o no LANMGR_LOG_DIR. Con la copia
rem     caen en la carpeta temporal y no ensucian los registros reales.
rem  LANMGR_DB_PATH y LANMGR_LOG_DIR apuntan ademas a esa misma carpeta, y
rem  cualquier otra LANMGR_* heredada se quita para probar con los valores
rem  por defecto. Se usa goto en vez de bloques ( ) porque la ruta temporal
rem  puede traer parentesis.
rem ===================================================================
:run_selftest
setlocal
set "ST_CODE=sin ejecutar"
set "ST_DIR=%TEMP%\AdministradorLAN-selftest-%RANDOM%-%RANDOM%"
if exist "%ST_DIR%" set "ST_DIR=%ST_DIR%-%RANDOM%"
if exist "%ST_DIR%" goto :selftest_no_dir
mkdir "%ST_DIR%\data" >> "%LOG%" 2>&1
mkdir "%ST_DIR%\logs" >> "%LOG%" 2>&1
if not exist "%ST_DIR%\logs" goto :selftest_no_dir
echo. >> "%LOG%"
echo --- Autotest del ejecutable en "%ST_DIR%" --- >> "%LOG%"
copy /b /y "dist\AdministradorLAN-test.exe" "%ST_DIR%\AdministradorLAN-test.exe" >> "%LOG%" 2>&1
if errorlevel 1 goto :selftest_failed
for /f "tokens=1 delims==" %%V in ('set LANMGR_ 2^>nul') do set "%%V="
set "LANMGR_DB_PATH=%ST_DIR%\data\lanmanager.db"
set "LANMGR_LOG_DIR=%ST_DIR%\logs"
start "" /wait "%ST_DIR%\AdministradorLAN-test.exe" --selftest
set "ST_CODE=%ERRORLEVEL%"
echo Codigo de salida del autotest: %ST_CODE% >> "%LOG%"
if exist "%ST_DIR%\logs\selftest_result.txt" type "%ST_DIR%\logs\selftest_result.txt" >> "%LOG%"
if not "%ST_CODE%"=="0" goto :selftest_failed
findstr /c:"RESULTADO SELFTEST: OK" "%ST_DIR%\logs\selftest_result.txt" >nul 2>&1
if errorlevel 1 goto :selftest_failed
if not exist "%ST_DIR%\data\lanmanager.db" goto :selftest_failed
echo AUTOTEST: OK - el ejecutable arranco y respondio. >> "%LOG%"
rmdir /s /q "%ST_DIR%" >nul 2>&1
endlocal & exit /b 0

:selftest_no_dir
echo ERROR: no se pudo crear una carpeta temporal nueva para el autotest ("%ST_DIR%"). >> "%LOG%"
endlocal & exit /b 1

:selftest_failed
echo ERROR: el autotest del ejecutable fallo, codigo de salida: %ST_CODE%. >> "%LOG%"
echo        Se conserva "%ST_DIR%" para revisarlo: >> "%LOG%"
echo        logs\selftest_result.txt, logs\console.log, logs\launcher.log y logs\app.log. >> "%LOG%"
endlocal & exit /b 1
