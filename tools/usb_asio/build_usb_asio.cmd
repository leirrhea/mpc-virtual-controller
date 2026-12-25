@echo off
rem Build the standalone "MPC USB ASIO" driver and its ASIO host test (w64devkit g++).
set "PATH=C:\tools\w64devkit\w64devkit\bin;%PATH%"
cd /d "%~dp0"
g++ -shared -O2 -static-libgcc -static-libstdc++ -o mpc_usb_asio.dll mpc_usb_asio.cpp -lole32 -loleaut32 -luuid -ladvapi32 -lwinmm
if errorlevel 1 exit /b 1
g++ -O2 -static-libgcc -static-libstdc++ -o asio_usb_test.exe asio_usb_test.cpp -lole32 -luuid
if errorlevel 1 exit /b 1
echo Built mpc_usb_asio.dll and asio_usb_test.exe
