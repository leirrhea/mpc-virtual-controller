@echo off
rem Launch the packaged controller (no console window).
cd /d "%~dp0"
if exist "%~dp0release\dist\MPC Virtual Controller.exe" (
  start "" "%~dp0release\dist\MPC Virtual Controller.exe" %*
) else (
  echo MPC Virtual Controller.exe not found. Run build_exe.cmd first.
  pause
)
