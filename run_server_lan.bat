@echo off
rem ===================================================================
rem  Inicia el servidor accesible desde TODA la LAN (host 0.0.0.0),
rem  para entrar desde el celular/laptop a http://IP-DE-ESTA-PC:18765
rem
rem  El dashboard EXIGE inicio de sesion (server.auth_required=true por
rem  defecto). La cuenta de administrador solo puede crearse desde esta
rem  misma PC en http://localhost:18765/ ; desde el resto de la red solo
rem  se puede iniciar sesion. Si pusieras auth_required=false, cualquiera
rem  en la red veria y controlaria el panel.
rem ===================================================================
cd /d "%~dp0"
if not exist ".venv\Scripts\activate.bat" (
  echo No existe el entorno virtual. Ejecuta primero setup.bat
  pause
  goto :eof
)
call ".venv\Scripts\activate.bat"
echo.
echo   Exponiendo el dashboard en toda la LAN, protegido por inicio de sesion.
echo   Si aun no creaste la cuenta, hazlo en esta PC: http://localhost:18765/
echo.
echo   Averigua la IP de esta PC con:  ipconfig
echo   Luego entra desde otro dispositivo a:  http://IP-DE-ESTA-PC:18765/
echo.
python main.py --host 0.0.0.0
