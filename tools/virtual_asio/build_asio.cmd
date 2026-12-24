@echo off
rem Build the x64 "MPC Virtual ASIO" driver and its test probe (w64devkit g++).
set "PATH=C:\tools\w64devkit\w64devkit\bin;%PATH%"
cd /d "%~dp0"
g++ -shared -O2 -static-libgcc -static-libstdc++ -o mpc_virtual_asio.dll mpc_virtual_asio.cpp -lole32 -lwinmm
if errorlevel 1 exit /b 1
g++ -O2 -static-libgcc -static-libstdc++ -o asio_tap_probe.exe asio_tap_probe.cpp -lole32 -luuid
if errorlevel 1 exit /b 1
echo Built mpc_virtual_asio.dll and asio_tap_probe.exe
