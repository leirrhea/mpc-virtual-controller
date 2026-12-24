@echo off
rem Rebuild the standalone Windows exe (PyInstaller --onefile --windowed).
cd /d "%~dp0"
python -m PyInstaller --noconfirm --onefile --windowed --clean ^
  --name "MPC Virtual Controller" ^
  --icon "%~dp0mpc_icon.ico" ^
  --add-data "%~dp0buttons.conf;." ^
  --add-data "%~dp0profile_meta.json;." ^
  --add-data "%~dp0mpc_icon.ico;." ^
  --add-data "%~dp0mpc_icon.png;." ^
  --add-data "%~dp0usbmon_reader;." ^
  --add-data "%~dp0linkaudio.js;." ^
  --add-data "%~dp0linkaudio-worklet.js;." ^
  --add-data "%~dp0mvcQlinks.lua;." ^
  --add-data "%~dp0third_party\linkaudio\bin\linkaudio-rx.exe;." ^
  --add-data "%~dp0third_party\linkaudio\bin\linkaudio-rx-armv7;." ^
  --add-data "%~dp0third_party\asio\bin\asio_out.exe;." ^
  --add-data "%~dp0third_party\audiotap\mvc_audiotap.so;." ^
  --add-data "%~dp0tools\virtual_asio\mpc_virtual_asio.dll;." ^
  --add-data "%~dp0devices;devices" ^
  --distpath "%~dp0release\dist" ^
  --workpath "%~dp0release\build" ^
  --specpath "%~dp0release" ^
  "%~dp0mpc_virtual_controller.py"
if exist "%~dp0LICENSE" copy /Y "%~dp0LICENSE" "%~dp0release\dist\LICENSE" >nul
if exist "%~dp0THIRD_PARTY.txt" copy /Y "%~dp0THIRD_PARTY.txt" "%~dp0release\dist\THIRD_PARTY.txt" >nul
