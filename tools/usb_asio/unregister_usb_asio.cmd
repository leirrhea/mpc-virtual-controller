@echo off
rem Unregister "MPC USB ASIO".
setlocal
net session >nul 2>&1
if errorlevel 1 (
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
set "CLSID={B7E4C2A1-9D63-4F1B-8A55-2C7E6F0D9A31}"
reg delete "HKLM\SOFTWARE\ASIO\MPC USB ASIO" /f >nul 2>&1
reg delete "HKLM\SOFTWARE\Classes\CLSID\%CLSID%" /f >nul 2>&1
reg delete "HKCU\SOFTWARE\ASIO\MPC USB ASIO" /f >nul 2>&1
reg delete "HKCU\SOFTWARE\Classes\CLSID\%CLSID%" /f >nul 2>&1
echo Unregistered MPC USB ASIO. (The DLL in %LOCALAPPDATA%\MPC USB ASIO can be deleted.)
