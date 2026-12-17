@echo off
rem Rebuild the tiny armv7 usbmon helper used on the MPC (needs Zig on PATH).
cd /d "%~dp0"
zig cc -target arm-linux-gnueabihf.2.31 -O2 -o usbmon_reader usbmon_reader.c
if errorlevel 1 exit /b 1
echo built usbmon_reader
