@echo off
rem Register "MPC Virtual ASIO" (32 inputs = Out 1/2..31/32, 44.1 kHz).
rem Run as administrator so DAWs that only scan HKLM\SOFTWARE\ASIO (e.g. REAPER) see it.
setlocal
set "SRC=%~dp0mpc_virtual_asio.dll"
if not exist "%SRC%" (
  echo mpc_virtual_asio.dll not found next to this script.
  exit /b 1
)
set "DIR=%LOCALAPPDATA%\MPC Virtual Controller"
if not exist "%DIR%" mkdir "%DIR%"
copy /Y "%SRC%" "%DIR%\mpc_virtual_asio.dll" >nul
set "DLL=%DIR%\mpc_virtual_asio.dll"
set "CLSID={7A3C1B52-4E21-4C9A-9B1D-5A2F6E770142}"
set "DESC=MPC Virtual ASIO (MPC Virtual Controller engine tap)"
reg add "HKLM\SOFTWARE\ASIO\MPC Virtual ASIO" /v CLSID /t REG_SZ /d "%CLSID%" /f >nul
reg add "HKLM\SOFTWARE\ASIO\MPC Virtual ASIO" /v Description /t REG_SZ /d "%DESC%" /f >nul
reg add "HKLM\SOFTWARE\Classes\CLSID\%CLSID%\InprocServer32" /ve /t REG_SZ /d "%DLL%" /f >nul
reg add "HKLM\SOFTWARE\Classes\CLSID\%CLSID%\InprocServer32" /v ThreadingModel /t REG_SZ /d Apartment /f >nul
reg add "HKCU\SOFTWARE\ASIO\MPC Virtual ASIO" /v CLSID /t REG_SZ /d "%CLSID%" /f >nul
reg add "HKCU\SOFTWARE\ASIO\MPC Virtual ASIO" /v Description /t REG_SZ /d "%DESC%" /f >nul
reg add "HKCU\SOFTWARE\Classes\CLSID\%CLSID%\InprocServer32" /ve /t REG_SZ /d "%DLL%" /f >nul
reg add "HKCU\SOFTWARE\Classes\CLSID\%CLSID%\InprocServer32" /v ThreadingModel /t REG_SZ /d Apartment /f >nul
echo Registered MPC Virtual ASIO: %DLL%
