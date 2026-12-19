@echo off
rem Builds "Force Virtual Controller.exe": the Force panel plus the add-in starter in one program, no console windows.
rem Needs Python with Pillow, zstandard, lz4 and PyInstaller (installed below if missing).
cd /d "%~dp0"
python -c "import PyInstaller, PIL, zstandard, lz4.block" 2>nul || python -m pip install --quiet pyinstaller pillow zstandard lz4
python -m PyInstaller --noconfirm --onefile --windowed --clean ^
  --name "Force Virtual Controller" ^
  --icon "%~dp0force_icon.ico" ^
  --hidden-import force_panel --hidden-import force_layout --hidden-import force_font5x7 ^
  --hidden-import akai_screen --hidden-import zstandard --hidden-import lz4.block ^
  --add-data "%~dp0buttons.conf;." ^
  --add-data "%~dp0buttons_force.conf;." ^
  --add-data "%~dp0force;force" ^
  --add-data "%~dp0profile_meta.json;." ^
  --add-data "%~dp0mpc_icon.ico;." ^
  --add-data "%~dp0mpc_icon.png;." ^
  --add-data "%~dp0force_icon.ico;." ^
  --add-data "%~dp0force_icon.png;." ^
  --add-data "%~dp0usbmon_reader;." ^
  --add-data "%~dp0addin-crossfader\mpc_remote_addin.so;addin-crossfader" ^
  --distpath "%~dp0release\dist" ^
  --workpath "%~dp0release\build-force" ^
  --specpath "%~dp0release" ^
  "%~dp0force_launcher.py"
if errorlevel 1 (echo Build failed. & pause & exit /b 1)
if exist "%~dp0LICENSE" copy /Y "%~dp0LICENSE" "%~dp0release\dist\LICENSE" >nul
if exist "%~dp0THIRD_PARTY.txt" copy /Y "%~dp0THIRD_PARTY.txt" "%~dp0release\dist\THIRD_PARTY.txt" >nul
echo.
echo Done: release\dist\Force Virtual Controller.exe
