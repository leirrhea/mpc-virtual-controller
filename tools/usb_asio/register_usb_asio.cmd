@echo off
rem Register "MPC USB ASIO" (standalone: 32 inputs = MPC Out 1/2..31/32, 6 outputs = MPC In 3/4..7/8).
rem Needs the MPC USB audio add-in (tools\usb_audio) running on the MPC; no controller app required.
rem Run as administrator so DAWs that only scan HKLM\SOFTWARE\ASIO (REAPER, MixPlexus, ...) see it.
setlocal
net session >nul 2>&1
if errorlevel 1 (
  echo Requesting administrator rights...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
set "SRC=%~dp0mpc_usb_asio.dll"
if not exist "%SRC%" (
  echo mpc_usb_asio.dll not found next to this script.
  exit /b 1
)
set "DIR=%LOCALAPPDATA%\MPC USB ASIO"
if not exist "%DIR%" mkdir "%DIR%"
copy /Y "%SRC%" "%DIR%\mpc_usb_asio.dll" >nul
set "DLL=%DIR%\mpc_usb_asio.dll"
set "CLSID={B7E4C2A1-9D63-4F1B-8A55-2C7E6F0D9A31}"
set "DESC=MPC USB ASIO (MPC USB Audio 32 in / 6 out)"
rem Machine-wide entries (DAWs like REAPER / MixPlexus scan HKLM\SOFTWARE\ASIO)
reg add "HKLM\SOFTWARE\ASIO\MPC USB ASIO" /v CLSID /t REG_SZ /d "%CLSID%" /f >nul
reg add "HKLM\SOFTWARE\ASIO\MPC USB ASIO" /v Description /t REG_SZ /d "%DESC%" /f >nul
reg add "HKLM\SOFTWARE\Classes\CLSID\%CLSID%\InprocServer32" /ve /t REG_SZ /d "%DLL%" /f >nul
reg add "HKLM\SOFTWARE\Classes\CLSID\%CLSID%\InprocServer32" /v ThreadingModel /t REG_SZ /d Apartment /f >nul
rem Per-user entries too (CoCreateInstance / hosts that scan HKCU)
reg add "HKCU\SOFTWARE\ASIO\MPC USB ASIO" /v CLSID /t REG_SZ /d "%CLSID%" /f >nul
reg add "HKCU\SOFTWARE\ASIO\MPC USB ASIO" /v Description /t REG_SZ /d "%DESC%" /f >nul
reg add "HKCU\SOFTWARE\Classes\CLSID\%CLSID%\InprocServer32" /ve /t REG_SZ /d "%DLL%" /f >nul
reg add "HKCU\SOFTWARE\Classes\CLSID\%CLSID%\InprocServer32" /v ThreadingModel /t REG_SZ /d Apartment /f >nul
echo Registered MPC USB ASIO: %DLL%
echo Open your DAW / MixPlexus, choose "MPC USB ASIO" (44.1 kHz), inputs 1..32 = MPC Out 1/2..31/32,
echo outputs 1..6 = MPC In 3/4, 5/6, 7/8.
